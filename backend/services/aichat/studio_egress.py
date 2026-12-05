"""Public-web-only package access via a Unix socket, with no Docker network.

The editor cannot reach the host, Docker, LAN or platform APIs. DNS is resolved
and checked here, and connections are pinned to that address (no rebinding).
"""
import base64
import ipaddress
import os
import select
import socket
import socketserver
import threading
from urllib.parse import urlsplit, unquote


def public_address(host, port):
    if port not in (80, 443) or not host or '%' in host:
        raise ValueError('Only public HTTP/HTTPS package sources are allowed')
    addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global or ipaddress.ip_address(a[4][0]).is_multicast for a in addresses):
        raise ValueError('Private, local and reserved destinations are blocked')
    return addresses[0][4][0]


def read_header(stream):
    data = b''
    while not data.endswith(b'\r\n\r\n'):
        part = stream.recv(1)
        if not part or len(data) >= 32768:
            raise ValueError('Invalid proxy request')
        data += part
    return data


def relay(left, right):
    while True:
        readable, _, _ = select.select([left, right], [], [], 120)
        if not readable:
            return
        for src in readable:
            data = src.recv(65536)
            if not data:
                return
            (right if src is left else left).sendall(data)


def connect_public(host, port):
    address = public_address(host, port)
    # Honor the trusted operator's HTTP proxy, never a model-supplied proxy.
    from backend.services.shared.network_proxy_service import get_effective_proxy
    upstream = get_effective_proxy(for_worker=True)
    if not upstream:
        return socket.create_connection((address, port), timeout=25)
    proxy = urlsplit(upstream)
    if proxy.scheme != 'http':
        raise ValueError('Studio package access requires a trusted HTTP CONNECT proxy or direct egress')
    sock = socket.create_connection((proxy.hostname, proxy.port or 80), timeout=25)
    try:
        target = f'[{address}]:{port}' if ':' in address else f'{address}:{port}'
        auth = ''
        if proxy.username:
            token = base64.b64encode(f'{unquote(proxy.username)}:{unquote(proxy.password or "")}'.encode()).decode()
            auth = f'Proxy-Authorization: Basic {token}\r\n'
        sock.sendall(f'CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n{auth}\r\n'.encode())
        if read_header(sock).split(b' ', 2)[1] != b'200':
            raise ValueError('Trusted upstream proxy refused the connection')
        return sock
    except BaseException:
        sock.close()
        raise


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        if not self.server.slots.acquire(blocking=False):
            return
        remote = None
        try:
            self.request.settimeout(30)
            header = read_header(self.request)
            lines = header.decode('latin1').split('\r\n')
            method, target, version = lines[0].split(' ')
            if method == 'CONNECT':
                url = urlsplit('//' + target)
            elif method in ('GET', 'HEAD'):
                url = urlsplit(target)
                if url.scheme != 'http' or url.username or url.password:
                    raise ValueError('Use an HTTP URL or HTTPS CONNECT')
            else:
                raise ValueError('Unsupported HTTP proxy method')
            remote = connect_public(url.hostname, url.port or (443 if method == 'CONNECT' else 80))
            if method == 'CONNECT':
                self.request.sendall(b'HTTP/1.1 200 Connection established\r\n\r\n')
            else:
                path = url.path or '/'
                if url.query:
                    path += '?' + url.query
                kept = [line for line in lines[1:] if line and line.split(':', 1)[0].lower()
                        not in {'host', 'connection', 'proxy-connection', 'proxy-authorization', 'content-length', 'transfer-encoding'}]
                remote.sendall((f'{method} {path} HTTP/1.1\r\nHost: {url.netloc}\r\nConnection: close\r\n'
                                + '\r\n'.join(kept) + '\r\n\r\n').encode('latin1'))
            relay(self.request, remote)
        except (OSError, ValueError, IndexError):
            try:
                self.request.sendall(b'HTTP/1.1 403 Forbidden\r\nConnection: close\r\nContent-Length: 0\r\n\r\n')
            except OSError:
                pass
        finally:
            if remote:
                remote.close()
            self.server.slots.release()


class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    def __init__(self, path):
        self.slots = threading.BoundedSemaphore(16)
        # A short descriptor path avoids AF_UNIX's 108-byte filename limit
        # without changing the process-wide working directory.
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            super().__init__(f'/proc/self/fd/{fd}/{path.name}', Handler)
        finally:
            os.close(fd)


# Runs only on loopback inside the network=none editor container.
BRIDGE = r'''
import socket, socketserver, select
class Bridge(socketserver.BaseRequestHandler):
    def handle(self):
        remote = socket.socket(socket.AF_UNIX)
        try:
            remote.connect('/run/studio-egress/proxy.sock')
            while True:
                ready, _, _ = select.select([self.request, remote], [], [], 120)
                if not ready: break
                for src in ready:
                    data = src.recv(65536)
                    if not data: return
                    (remote if src is self.request else self.request).sendall(data)
        finally: remote.close()
class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
Server(('127.0.0.1', 18743), Bridge).serve_forever()
'''
