r"""
onvif.py - finds CCTV cameras in the network and asks them for their video address.

ONVIF is the common language of almost all CCTV brands (CP Plus, Dahua, Hikvision, Uniview, Tapo, Honeywell, Axis ...).
So nobody has to know the video address of each brand: IP address, user name and password are enough.

  search()    "who is a camera here?"  1. a short question to the whole network (WS-Discovery), every ONVIF camera answers
                                       2. for cameras that stay silent: which addresses answer on the video ports 554 and 8080
  streams()   sign in at one camera or recorder and get all its video streams. A recorder (DVR/NVR) gives one per channel
Only addresses of the own private network are asked, and only when an administrator presses the button.
"""
import base64
import hashlib
import ipaddress
import os
import re
import socket
import threading
import time
import uuid
import xml.etree.ElementTree as xml
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, unquote, urlsplit
from xml.sax.saxutils import escape

GROUP = ("239.255.255.250", 3702)
VIDEO_PORT, PHONE_PORT = 554, 8080
MOST_BYTES = 2_000_000

PROBE = """<?xml version="1.0" encoding="UTF-8"?><e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope" xmlns:w="http://schemas.xmlsoap.org/ws/2004/08/addressing"
 xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery" xmlns:n="http://www.onvif.org/ver10/network/wsdl"><e:Header><w:MessageID>uuid:{id}</w:MessageID>
<w:To>urn:schemas-xmlsoap-org:ws:2005:04:discovery</w:To><w:Action>http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</w:Action></e:Header>
<e:Body><d:Probe><d:Types>n:NetworkVideoTransmitter</d:Types></d:Probe></e:Body></e:Envelope>"""

ENVELOPE = """<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" xmlns:tds="http://www.onvif.org/ver10/device/wsdl"
 xmlns:trt="http://www.onvif.org/ver10/media/wsdl" xmlns:tt="http://www.onvif.org/ver10/schema">{head}<s:Body>{body}</s:Body></s:Envelope>"""

LOGIN = """<s:Header><Security s:mustUnderstand="1" xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"><UsernameToken>
<Username>{user}</Username><Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest">{digest}</Password>
<Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary">{nonce}</Nonce>
<Created xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd">{created}</Created></UsernameToken></Security></s:Header>"""


class CameraError(Exception):
    """The text is made for the user. It never contains the password."""


# ---------------------------------------------------------------- search
def own_networks():
    """The private networks of this computer: [(own address, network)]. Never more than 254 addresses each."""
    import psutil
    up = {name for name, state in psutil.net_if_stats().items() if state.isup}
    result = []
    for name, addresses in psutil.net_if_addrs().items():
        for a in addresses if name in up else []:
            if a.family == socket.AF_INET:
                own = ipaddress.ip_address(a.address)
                if own.is_private and not own.is_loopback and not own.is_link_local:
                    result.append((a.address, ipaddress.ip_network(f"{a.address}/24", strict=False)))
    return result


def tag(node):
    return node.tag.rsplit("}", 1)[-1]


def texts(node, name):
    return [(n.text or "").strip() for n in node.iter() if tag(n) == name]


def ask_everybody(own, seconds=3.0):
    """WS-Discovery on one network card -> {address: {"host", "service", "name"}}"""
    found = {}
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(own))
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
        sock.bind((own, 0))
        question = PROBE.format(id=uuid.uuid4()).encode()
        end, again = time.time() + seconds, 0.0
        while time.time() < end:
            if time.time() >= again:                              # one question can get lost: ask once a second
                sock.sendto(question, GROUP)
                again = time.time() + 1
            sock.settimeout(max(0.05, min(again, end) - time.time()))
            try:
                data, (host, _) = sock.recvfrom(65535)
                answer = xml.fromstring(data)
            except (OSError, xml.ParseError):
                continue
            services = " ".join(texts(answer, "XAddrs")).split()
            service = next((s for s in services if urlsplit(s).hostname == host), None)
            scopes = " ".join(texts(answer, "Scopes")).split()
            words = {k: unquote(s.rsplit("/", 1)[-1]).replace("_", " ")[:40] for s in scopes for k in ("name", "hardware") if f"/{k}/" in s.lower()}
            name = " ".join(dict.fromkeys(w for w in (words.get("name"), words.get("hardware")) if w))
            if services:
                found[host] = {"host": host, "service": service or f"http://{host}/onvif/device_service", "name": name[:60]}
    except OSError:
        pass                                                      # this network card allows no broadcast
    finally:
        sock.close()
    return found


def is_open(host, port, timeout=0.6):
    try:
        socket.create_connection((host, port), timeout=timeout).close()
        return True
    except OSError:
        return False


def is_phone(host, port=PHONE_PORT):
    """The IP Webcam app shows its name on the start page."""
    import requests
    try:
        with requests.get(f"http://{host}:{port}/", timeout=2, stream=True, allow_redirects=False) as reply:
            return b"ip webcam" in reply.raw.read(4000, decode_content=True).lower()
    except Exception:
        return False


def search(networks=None, ports=(VIDEO_PORT, PHONE_PORT)):
    """-> [{"host", "kind": onvif / video / phone, "name", "service"}], sorted by address. Takes about 5 seconds."""
    networks = own_networks() if networks is None else networks
    found = {}
    with ThreadPoolExecutor(max_workers=96) as pool:
        questions = [pool.submit(ask_everybody, own) for own, _ in networks]
        own = {o for o, _ in networks}
        tries = {pool.submit(is_open, str(h), port): (str(h), port) for _, net in networks for h in (net.hosts() if net.num_addresses > 1 else net)
                 for port in ports if str(h) not in own or net.num_addresses == 1}
        for job, (host, port) in tries.items():
            if job.result():
                if port == ports[0]:
                    found.setdefault(host, {"host": host, "kind": "video", "name": "", "service": None})
                elif is_phone(host, port):
                    found[host] = {"host": host, "kind": "phone", "name": "Phone with the IP Webcam app", "service": None}
        for question in questions:
            for host, item in question.result().items():
                found[host] = dict(item, kind="onvif")
    return sorted(found.values(), key=lambda f: [int(p) for p in f["host"].split(".")])


# ---------------------------------------------------------------- one camera or recorder
class Device:
    def __init__(self, host, user, password, port=80, service=None):
        if service and urlsplit(service).hostname != host:        # never send a password to another address
            service = None
        self.host, self.user, self.password = host, user, password
        self.service = service or f"http://{host}:{port}/onvif/device_service"
        self.shift = 0.0                                          # clock of the camera minus our clock: a wrong clock refuses the sign-in

    def _own(self, address, default):
        """Cameras behind a router sometimes give an inner address: keep the host that we reached."""
        try:
            parts = urlsplit(address)
            return f"http://{self.host}:{parts.port or 80}{parts.path or '/'}" if parts.scheme in ("http", "https") else default
        except ValueError:
            return default

    def call(self, address, body, login=True, timeout=6):
        import requests
        from requests.auth import HTTPDigestAuth
        head = ""
        if login and self.user:
            nonce = os.urandom(16)
            created = (datetime.now(timezone.utc) + timedelta(seconds=self.shift)).strftime("%Y-%m-%dT%H:%M:%SZ")
            digest = base64.b64encode(hashlib.sha1(nonce + created.encode() + self.password.encode()).digest()).decode()
            head = LOGIN.format(user=escape(self.user), digest=digest, nonce=base64.b64encode(nonce).decode(), created=created)
        data, web = ENVELOPE.format(head=head, body=body).encode(), None
        for _ in range(2):
            try:
                with requests.Session() as session:
                    session.trust_env = False                     # a proxy of the college must not get camera passwords
                    reply = session.post(address, data=data, headers={"Content-Type": "application/soap+xml; charset=utf-8"}, timeout=timeout,
                                         allow_redirects=False, stream=True, auth=web)
                    content = reply.raw.read(MOST_BYTES, decode_content=True)
            except requests.RequestException:
                raise CameraError("The device does not answer the camera search (ONVIF). Check the address, or choose the brand by hand.") from None
            if reply.status_code == 401 and web is None and login and self.user:
                web = HTTPDigestAuth(self.user, self.password)    # some brands want the password this way
                continue
            break
        try:
            answer = xml.fromstring(content)
        except xml.ParseError:
            answer = None
        fault = " ".join(texts(answer, "Text") + texts(answer, "Value")) if answer is not None and any(tag(n) == "Fault" for n in answer.iter()) else ""
        if reply.status_code in (401, 403) or re.search(r"not\s?authori[sz]ed|authority", fault, re.I):
            raise CameraError("The user name or password is wrong. Some brands need an own ONVIF user: see the network settings of the camera.")
        if answer is None or fault or reply.status_code >= 400:
            raise CameraError("The device answered, but not like an ONVIF camera. ONVIF may be switched off in its network settings.")
        return answer

    def streams(self):
        """-> [{"source", "name", "width", "height", "uri"}]"""
        try:
            clock = self.call(self.service, "<tds:GetSystemDateAndTime/>", login=False)
            utc = next(n for n in clock.iter() if tag(n) == "UTCDateTime")
            v = {k: int(texts(utc, k)[0]) for k in ("Year", "Month", "Day", "Hour", "Minute", "Second")}
            theirs = datetime(v["Year"], v["Month"], v["Day"], v["Hour"], v["Minute"], min(59, v["Second"]), tzinfo=timezone.utc)
            self.shift = (theirs - datetime.now(timezone.utc)).total_seconds()
        except (CameraError, StopIteration, ValueError, IndexError):
            pass                                                  # not every camera tells its time: try with ours
        answer = self.call(self.service, "<tds:GetCapabilities><tds:Category>Media</tds:Category></tds:GetCapabilities>")
        media = next((x for n in answer.iter() if tag(n) == "Media" for x in texts(n, "XAddr")), "")
        media = self._own(media, self.service)
        result = []
        for profile in [n for n in self.call(media, "<trt:GetProfiles/>").iter() if tag(n) == "Profiles"][:300]:
            def first(name, node=profile):
                return (texts(node, name) or [""])[0]
            encoder = next((n for n in profile if tag(n) == "VideoEncoderConfiguration"), None)
            if encoder is None:
                continue
            size = [int(first(k, encoder)) if first(k, encoder).isdigit() else 0 for k in ("Width", "Height")]
            result.append({"token": profile.get("token", ""), "source": first("SourceToken") or "1", "name": first("Name")[:60], "width": size[0], "height": size[1]})
        if not result:
            raise CameraError("Signed in, but the device has no video stream.")

        def address(item):
            answer = self.call(media, "<trt:GetStreamUri><trt:StreamSetup><tt:Stream>RTP-Unicast</tt:Stream><tt:Transport><tt:Protocol>RTSP</tt:Protocol></tt:Transport>"
                               f"</trt:StreamSetup><trt:ProfileToken>{escape(item['token'])}</trt:ProfileToken></trt:GetStreamUri>")
            return (texts(answer, "Uri") or [""])[0]
        for item in result:
            try:
                item["uri"] = with_login(address(item), self.host, self.user, self.password)
            except (CameraError, ValueError):
                item["uri"] = ""
        return [r for r in result if r["uri"]]


def with_login(uri, host, user, password):
    parts = urlsplit(uri)
    if parts.scheme != "rtsp":
        return ""
    login = f"{quote(user, safe='')}:{quote(password, safe='')}@" if user else ""
    return f"rtsp://{login}{host}:{parts.port or VIDEO_PORT}{parts.path or '/'}" + (f"?{parts.query}" if parts.query else "")


def channels(streams):
    """One entry per real camera: [{"number", "sub", "main"}]. sub = small picture, enough for the AI; main = the sharpest one."""
    groups = {}
    for s in streams:
        groups.setdefault(s["source"], []).append(s)
    result = []
    for number, group in enumerate(groups.values(), 1):
        group.sort(key=lambda s: s["width"])
        result.append({"number": number, "sub": next((s for s in group if s["width"] >= 600), group[-1]), "main": group[-1]})
    return result


def connect(host, user, password, port=80, service=None):
    return channels(Device(host, user, password, port, service).streams())
