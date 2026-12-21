"""Renew authorised OAuth2 Proxy sessions without browser or stored cookies."""
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import httpx

from .agent_platform_client import origin


class LoginForm(HTMLParser):
    def __init__(self):
        super().__init__()
        self.action, self.hidden, self.inside = None, {}, False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'form' and attrs.get('id') == 'kc-form-login':
            self.action, self.inside = attrs.get('action'), True
        if self.inside and tag == 'input' and attrs.get('type') == 'hidden' and attrs.get('name'):
            self.hidden[attrs['name']] = attrs.get('value', '')

    def handle_endtag(self, tag):
        if tag == 'form':
            self.inside = False


class LakeSso:
    def __init__(self, identity_origin, application_origins, username, password, client=None):
        self.identity = origin(identity_origin)
        self.applications = {origin(o) for o in application_origins}
        if self.identity in self.applications or not username or not password:
            raise ValueError('Separate identity and application origins and credentials are required')
        self.username, self.password = username, password
        self.client = client or httpx.Client(timeout=httpx.Timeout(45, connect=10),
                                             trust_env=False, follow_redirects=False)

    def check_url(self, url, app):
        parsed = urlsplit(url)
        if (parsed.username or parsed.password or parsed.fragment or
                parsed.scheme + '://' + parsed.netloc not in {app, self.identity}):
            raise RuntimeError('SSO redirect left the configured application and identity provider')
        return url

    def ensure(self, application):
        app = origin(application)
        if app not in self.applications:
            raise ValueError('Unconfigured SSO application')
        probe = self.client.get(app + '/oauth2/auth')
        if probe.status_code in (200, 202):
            return
        if probe.status_code not in (301, 302, 303, 307, 308, 401, 403):
            raise RuntimeError('SSO session probe is unavailable')
        url, submitted = app + '/oauth2/start?rd=/', False
        response = None
        for _ in range(16):
            response = self.client.get(self.check_url(url, app))
            if response.status_code in (301, 302, 303, 307, 308):
                url = self.check_url(urljoin(str(response.url), response.headers['location']), app)
                continue
            response.raise_for_status()
            response_origin = urlsplit(str(response.url))
            if response_origin.scheme + '://' + response_origin.netloc == app:
                break
            form = LoginForm()
            form.feed(response.text)
            if not form.action or submitted:
                raise RuntimeError('SSO needs interactive authentication or rejected the service credentials')
            action = self.check_url(urljoin(str(response.url), form.action), app)
            parsed = urlsplit(action)
            if (parsed.scheme + '://' + parsed.netloc != self.identity or
                    not parsed.path.startswith('/realms/') or '/login-actions/authenticate' not in parsed.path):
                raise RuntimeError('Refusing to send credentials outside the configured login action')
            response = self.client.post(action, data={**form.hidden, 'username': self.username,
                                        'password': self.password, 'credentialId': ''})
            submitted = True
            if response.status_code not in (302, 303):
                raise RuntimeError('SSO credentials were not accepted')
            url = self.check_url(urljoin(str(response.url), response.headers['location']), app)
        else:
            raise RuntimeError('SSO redirect limit exceeded')
        if self.client.get(app + '/oauth2/auth').status_code not in (200, 202):
            raise RuntimeError('SSO login did not establish an authorised application session')

    def close(self):
        self.client.close()
