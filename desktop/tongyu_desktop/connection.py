"""Loopback-only SSH forwarding. No shell, no host-key trust on first use."""
import select
import socketserver
import threading
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse


class ConnectionErrorSafe(RuntimeError):
    pass


@dataclass(frozen=True)
class ConnectionSettings:
    mode: str = 'ssh'
    host: str = ''
    port: int = 58222
    ssh_user: str = ''
    known_hosts: str = str(Path.home() / '.ssh' / 'known_hosts')
    brain_url: str = ''

    def validate(self):
        if self.mode not in ('ssh', 'forwarded', 'demo', 'dev', 'https'):
            raise ConnectionErrorSafe('Unsupported connection mode')
        if self.mode == 'https':
            try:
                u=urlparse(self.brain_url)
                valid = (u.scheme=='https' and u.hostname and not u.username and not u.password
                         and u.path in ('','/') and not u.query and not u.fragment
                         and (u.port is None or 1 <= u.port <= 65535)
                         and not any(c.isspace() or ord(c) < 32 for c in self.brain_url)
                         and '\\' not in self.brain_url)
            except ValueError:
                valid = False
            if not valid:
                raise ConnectionErrorSafe('Administrator must configure a trusted HTTPS Brain origin')
        if self.mode == 'ssh':
            if not self.host or any(c.isspace() for c in self.host) or not self.ssh_user.strip():
                raise ConnectionErrorSafe('SSH host and username are required')
            if not 1 <= self.port <= 65535:
                raise ConnectionErrorSafe('Invalid SSH port')
            if not Path(self.known_hosts).expanduser().is_file():
                raise ConnectionErrorSafe('SSH known_hosts file is missing. Verify the host in OpenSSH first.')


class _ForwardServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    block_on_close = False


class _ForwardHandler(socketserver.BaseRequestHandler):
    def handle(self):
        channel = None
        try:
            channel = self.server.transport.open_channel(
                'direct-tcpip', ('127.0.0.1', 18760), self.client_address, timeout=10
            )
            self.request.settimeout(30)
            channel.settimeout(30)
            reads = [self.request, channel]
            while reads:
                if not self.server.transport.is_active():
                    break
                ready, _, _ = select.select(reads, [], [], 1)
                for endpoint in ready:
                    peer = channel if endpoint is self.request else self.request
                    data = endpoint.recv(65536)
                    if not data:
                        reads.remove(endpoint)
                        try:
                            peer.shutdown(1)
                        except OSError:
                            pass
                    else:
                        peer.sendall(data)
        except Exception:
            # No credentials, requests, or remote payloads in logs.
            pass
        finally:
            if channel is not None:
                channel.close()


class Tunnel:
    def __init__(self, settings):
        self.settings = settings
        self.ssh = None
        self.server = None
        self.thread = None
        self.port = 18761 if settings.mode == 'dev' else 18760

    def open(self, password=''):
        self.settings.validate()
        if self.settings.mode in ('forwarded', 'dev', 'https'):
            return self.base_url
        if self.settings.mode == 'demo':
            raise ConnectionErrorSafe('Offline demo does not open a tunnel')
        if not password:
            raise ConnectionErrorSafe('SSH password is required')
        import paramiko
        self.ssh = paramiko.SSHClient()
        self.ssh.set_missing_host_key_policy(paramiko.RejectPolicy())
        try:
            self.ssh.load_host_keys(str(Path(self.settings.known_hosts).expanduser()))
            self.ssh.connect(self.settings.host, port=self.settings.port,
                             username=self.settings.ssh_user, password=password,
                             allow_agent=False, look_for_keys=False, timeout=15,
                             auth_timeout=20, banner_timeout=20)
            transport = self.ssh.get_transport()
            if not transport or not transport.is_authenticated():
                raise ConnectionErrorSafe('SSH authentication did not complete')
            transport.set_keepalive(20)
            self.server = _ForwardServer(('127.0.0.1', 0), _ForwardHandler)
            self.server.transport = transport
            self.port = self.server.server_address[1]
            self.thread = threading.Thread(target=self.server.serve_forever,
                                           kwargs={'poll_interval': .2}, daemon=True)
            self.thread.start()
            return self.base_url
        except paramiko.BadHostKeyException:
            self.close()
            raise ConnectionErrorSafe('SSH host key changed. Verify with the administrator; do not bypass verification.') from None
        except paramiko.AuthenticationException:
            self.close()
            raise ConnectionErrorSafe('SSH authentication failed. Check SSH credentials, not Tongyu credentials.') from None
        except Exception as exc:
            self.close()
            raise ConnectionErrorSafe(f'SSH connection failed ({type(exc).__name__}). Check verified known_hosts and SCNet access.') from None

    @property
    def base_url(self):
        if self.settings.mode=='https': return self.settings.brain_url.rstrip('/')
        return f'http://127.0.0.1:{self.port}'

    def close(self):
        if self.server:
            if self.thread and self.thread.is_alive():
                self.server.shutdown()
            self.server.server_close()
            self.server = None
        if self.ssh:
            self.ssh.close()
            self.ssh = None
        if self.thread:
            self.thread.join(timeout=2)
            self.thread = None
