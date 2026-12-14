"""TFTP octet transfers. Keep path policy, session accounting and logs shared."""

import socket, threading, time, tempfile, select, queue
from pathlib import Path
from tftpy.TftpContexts import TftpContext
from tftpy.TftpStates import TftpStateExpectACK
from tftpy.TftpPacketTypes import TftpPacketWRQ
from core import virtual, local, check
from servers import Session, Transfer


def listen(manager, key, sock, c):
    # Retain a bounded set of completed WRQ sockets to re-ACK a lost final
    # response without holding a transfer slot or replaying a file write.
    finished = queue.Queue(32)
    pending = {}
    try:
        receive(manager, key, sock, c, finished, pending)
    finally:
        for udp in pending:
            udp.close()
        while not finished.empty():
            finished.get_nowait()[0].close()


def receive(manager, key, sock, c, finished, pending):
    while True:
        while not finished.empty():
            udp, num, ack = finished.get_nowait()
            if len(pending) >= 32:
                oldest = next(iter(pending))
                del pending[oldest]
                oldest.close()
            pending[udp] = (time.monotonic() + 5.5, num, ack)
        for udp, (expiry, _, _) in list(pending.items()):
            if time.monotonic() > expiry:
                del pending[udp]
                udp.close()
        try:
            ready, _, _ = select.select([sock, *pending], [], [], 0.2)
        except (OSError, ValueError):
            break
        for udp in ready:
            if udp is sock:
                continue
            _, num, ack = pending[udp]
            try:
                if udp.recv(65535)[:4] == b"\x00\x03" + num.to_bytes(2, "big"):
                    udp.send(ack)
                    manager.audit.log("TFTP", f"最終 ACK 再送 block={num}", "DEBUG")
            except OSError:
                pass
        if sock not in ready:
            continue
        try:
            request, addr = sock.recvfrom(65535)
        except (TimeoutError, ConnectionResetError):
            continue
        except OSError:
            break
        if (
            not 6 <= len(request) <= 512
            or request[:2] not in (b"\0\1", b"\0\2")
            or not addr[1]
        ):
            continue
        with manager.lock:
            if manager.listeners.get(key) is not sock:
                break
            if any(s.key == key and s.addr == addr for s in manager.sessions.values()):
                # A duplicated request is served by the existing TID's retry timer.
                continue
            if len(manager.sessions) >= c["limit"]:
                manager.audit.log("TFTP", f"接続上限 {addr}", "WARN")
                continue
            try:
                ctx = TftpContext(
                    *addr, timeout=min(2, c["timeout"]), localip=c["ip"], flock=False
                )
                ctx.tidport = addr[1]
                ctx.sock.connect(addr)
                ctx.sock.settimeout(0.2)
            except OSError as e:
                manager.audit.log("TFTP", f"転送ソケット作成失敗 {e}", "ERROR")
                continue
            s = Session(manager, "TFTP", ctx.sock, addr)
            s.key = key
            s.user = "認証なし"
            manager.sessions[s.sid] = s
            threading.Thread(
                target=manager.client,
                args=(
                    s,
                    lambda session, x=ctx, b=request: serve(session, x, b, c, finished),
                ),
                daemon=True,
            ).start()


def serve(s, x, request, c, finished):
    state = TftpStateExpectACK(x)
    tmp = None
    ok = False

    def reject(code, reason):
        s.log(f"ERROR {code} {reason}", "WARN")
        if not s.abort.is_set():
            state.sendError(code)

    try:
        try:
            pkt = x.factory.parse(request)
        except Exception:
            return reject(4, "要求の形式または文字コードが不正です")
        upload = isinstance(pkt, TftpPacketWRQ)
        s.log(
            f'{"WRQ" if upload else "RRQ"} {pkt.filename} mode={pkt.mode} UDP {x.sock.getsockname()}'
        )
        if pkt.mode != "octet" or not pkt.filename:
            return reject(4, "octet のみ対応しています")
        if not c["tftp_write" if upload else "tftp_read"]:
            return reject(2, "権限がありません")
        root = local(c["root"])
        target = virtual(root, pkt.filename)
        if target.is_dir():
            return reject(2, "ファイルを指定してください")
        x.file_to_transfer = str(target)
        opts = {k.lower(): v for k, v in pkt.options.items()}
        x.options = {}
        if "blksize" in opts:
            if (
                not str(opts["blksize"]).isdecimal()
                or not 8 <= int(opts["blksize"]) <= 65464
            ):
                return reject(8, "blksize が不正です")
            x.options["blksize"] = int(opts["blksize"])
        if "tsize" in opts:
            if not str(opts["tsize"]).isdecimal() or int(opts["tsize"]) >= 2**63:
                return reject(8, "tsize が不正です")
            x.options["tsize"] = int(opts["tsize"]) if upload else target.stat().st_size
        if upload:
            if target.exists() and not c["tftp_overwrite"]:
                return reject(6, "上書き禁止")
            x.fileobj = tempfile.NamedTemporaryFile(
                prefix=".pfs-", dir=target.parent, delete=False
            )
            tmp = Path(x.fileobj.name)
        else:
            x.fileobj = target.open("rb")
        t = Transfer(s, target, upload)
        if x.options:
            state.sendOACK()
            s.log(f"OACK {x.options}", "DEBUG")
        elif upload:
            state.sendACK(0)
        else:
            x.next_block = 1
            x.pending_complete = state.sendDAT()
        if upload:
            x.next_block = 1
        retries = 0
        next_retry = time.monotonic() + x.timeout
        deadline = time.monotonic() + c["timeout"]
        while not s.abort.is_set():
            now = time.monotonic()
            if now >= deadline or (now >= next_retry and retries >= 4):
                s.log("応答タイムアウト", "WARN")
                return
            if now >= next_retry:
                state.resendLast()
                retries += 1
                next_retry = now + x.timeout
                s.log(
                    f'再送 {retries} block={getattr(x.last_pkt,"blocknumber",0)}',
                    "WARN",
                )
            try:
                raw = x.sock.recv(65535)
            except TimeoutError:
                continue
            if s.abort.is_set():
                return
            if raw[:2] == b"\0\5":
                s.log(
                    f'クライアント中断 status={int.from_bytes(raw[2:4],"big")}', "WARN"
                )
                return
            if (
                len(raw) < 4
                or (upload and (raw[:2] != b"\0\3" or len(raw) > x.getBlocksize() + 4))
                or (not upload and (raw[:2] != b"\0\4" or len(raw) != 4))
            ):
                return reject(4, "パケット形式が不正です")
            packet = x.factory.parse(raw)
            num = packet.blocknumber
            s.log(
                f'{"DATA" if upload else "ACK"} block={num} bytes={len(raw)-4}', "TRACE"
            )
            if num != x.next_block:
                if upload and num == (x.next_block - 1) % 65536 and t.count:
                    state.sendACK(num)
                continue
            retries = 0
            next_retry = time.monotonic() + x.timeout
            deadline = time.monotonic() + c["timeout"]
            if upload:
                t.count += x.fileobj.write(packet.data)
                if len(packet.data) < x.getBlocksize():
                    x.fileobj.close()
                    if (
                        tmp.stat().st_size != t.count
                        or x.options.get("tsize", t.count) != t.count
                    ):
                        return reject(3, "サイズ不一致")
                    if s.abort.is_set():
                        return
                    check(target, root)
                    if c["tftp_overwrite"]:
                        tmp.replace(target)
                    else:
                        tmp.rename(target)
                    tmp = None
                    state.sendACK(num)
                    ok = True
                    with s.manager.lock:
                        if (
                            s.manager.listeners.get(s.key) is not None
                            and not s.abort.is_set()
                            and not finished.full()
                        ):
                            try:
                                finished.put_nowait(
                                    (x.sock.dup(), num, x.last_pkt.buffer)
                                )
                            except OSError:
                                pass
                    return
                state.sendACK(num)
                x.next_block += 1
            else:
                # Only count bytes confirmed by the peer. Retries are not payload.
                t.count = x.metrics.bytes
                if state.handle(packet, *s.addr) is None:
                    ok = True
                    return
    except FileNotFoundError:
        return reject(1, "ファイルまたは親フォルダがありません")
    except FileExistsError:
        return reject(6, "同名ファイルがあります")
    except PermissionError:
        return reject(2, "パスまたは権限を確認してください")
    except OSError as e:
        if not s.abort.is_set():
            reject(3 if e.errno == 28 else 2, str(e))
    finally:
        if x.fileobj and not x.fileobj.closed:
            x.fileobj.close()
        if tmp:
            tmp.unlink(missing_ok=True)
        if s.transfer:
            s.transfer.finish(ok)
