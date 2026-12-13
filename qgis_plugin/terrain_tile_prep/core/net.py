"""HTTP helper.

Inside QGIS every request goes through QgsBlockingNetworkRequest, so it uses
QGIS's proxy, SSL and authentication settings and can be cancelled. Outside
QGIS (tests) it falls back to urllib.
"""

import os
import time
import urllib.error
import urllib.parse
import urllib.request

USER_AGENT = ("TerrainTilePrep-QGIS-plugin/1.3 "
              "(+https://github.com/cjorgensenmd/dem-to-3d-print-blender)")


class HttpError(Exception):
    def __init__(self, message, status=None, body=b""):
        super().__init__(message)
        self.status = status
        self.body = body


try:
    from qgis.core import QgsBlockingNetworkRequest
    from qgis.PyQt.QtCore import QByteArray, QUrl
    from qgis.PyQt.QtNetwork import QNetworkRequest
    _HAVE_QGIS = True
except Exception:  # pragma: no cover - only outside QGIS
    _HAVE_QGIS = False


def _code(e):
    """Enum or int error code as an int (PyQt5 ints, PyQt6 enums)."""
    return int(getattr(e, "value", e))


def build_url(url, params=None):
    if not params:
        return url
    sep = "&" if "?" in url else "?"
    return url + sep + urllib.parse.urlencode(params)


def request(url, params=None, data=None, feedback=None, timeout=300):
    """GET (or POST form data, a dict or str) and return the body as bytes.

    Raises HttpError for network errors and HTTP status >= 400.
    """
    full = build_url(url, params)
    body = None
    if data is not None:
        body = data if isinstance(data, (bytes, bytearray)) else (
            urllib.parse.urlencode(data) if isinstance(data, dict) else str(data)).encode("utf-8")

    if _HAVE_QGIS:
        req = QNetworkRequest(QUrl(full))
        req.setRawHeader(b"User-Agent", USER_AGENT.encode())
        br = QgsBlockingNetworkRequest()
        if body is None:
            err = br.get(req, True, feedback)
        else:
            req.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader,
                          "application/x-www-form-urlencoded")
            err = br.post(req, QByteArray(bytes(body)), True, feedback)
        reply = br.reply()
        status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        try:
            status = int(status) if status is not None else None
        except (TypeError, ValueError):
            status = None
        content = reply.content().data()
        if _code(err) != 0:
            raise HttpError(br.errorMessage() or "network error", status, content)
        if status is not None and status >= 400:
            raise HttpError(f"HTTP {status}", status, content)
        return content

    req = urllib.request.Request(full, data=body, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        raise HttpError(f"HTTP {e.code}", e.code, e.read() if hasattr(e, "read") else b"")
    except Exception as e:  # URLError, timeouts
        raise HttpError(str(e))


def fetch_many(urls, parallel=6, feedback=None, is_canceled=None):
    """Download many small files (map tiles) at once.

    Returns {url: (status, bytes)}; status is the HTTP code, or None for a
    network failure. Inside QGIS this keeps up to `parallel` requests in
    flight on QGIS's network manager, driven by a local event loop in the
    calling thread (a QgsTask thread is a QThread, so this is safe there).
    """
    urls = list(dict.fromkeys(urls))
    results = {}
    if not urls:
        return results
    if not _HAVE_QGIS:
        for u in urls:
            try:
                results[u] = (200, request(u, feedback=feedback))
            except HttpError as e:
                results[u] = (e.status, b"")
        return results

    from qgis.core import QgsNetworkAccessManager
    from qgis.PyQt.QtCore import QEventLoop, QTimer

    nam = QgsNetworkAccessManager.instance()
    loop = QEventLoop()
    pending = list(urls)
    active = {}
    finished = []          # replies are deleted only after the loop: no address reuse mid-run
    counter = [0]

    def canceled():
        return (feedback is not None and feedback.isCanceled()) or \
               (is_canceled is not None and is_canceled())

    def start_next():
        while pending and len(active) < parallel and not canceled():
            u = pending.pop(0)
            req = QNetworkRequest(QUrl(u))
            req.setRawHeader(b"User-Agent", USER_AGENT.encode())
            rep = nam.get(req)
            k = counter[0]
            counter[0] += 1
            active[k] = (rep, u)
            rep.finished.connect(lambda k=k: done(k))

    def done(k):
        item = active.pop(k, None)
        if item is None:
            return
        rep, u = item
        try:
            st = rep.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
            try:
                st = int(st) if st is not None else None
            except (TypeError, ValueError):
                st = None
            ok = _code(rep.error()) == 0
            results[u] = (st if (ok or st) else None, rep.readAll().data() if ok else b"")
            finished.append(rep)
        except RuntimeError:
            results[u] = (None, b"")
        finally:
            if not canceled():
                start_next()
            if not active:
                loop.quit()

    def watchdog():
        if not canceled():
            return
        for k, (r, u) in list(active.items()):
            try:
                r.abort()             # emits finished -> done()
            except RuntimeError:
                active.pop(k, None)
                results[u] = (None, b"")
        if not active:
            loop.quit()

    timer = QTimer()
    timer.timeout.connect(watchdog)
    timer.start(250)
    start_next()
    if active:
        loop.exec()
    timer.stop()
    for r in finished:
        try:
            r.deleteLater()
        except RuntimeError:
            pass
    return results


def download_file(url, path, feedback=None, is_canceled=None, progress=None):
    """Stream a (large) download to a file. progress(done_bytes, total_bytes or 0).
    Writes path + '.part' first and renames it when complete."""
    part = path + ".part"
    if not _HAVE_QGIS:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=300) as r, open(part, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            done = 0
            while True:
                if is_canceled is not None and is_canceled():
                    raise HttpError("cancelled")
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
        os.replace(part, path)
        return path

    from qgis.core import QgsNetworkAccessManager
    from qgis.PyQt.QtCore import QEventLoop, QTimer

    nam = QgsNetworkAccessManager.instance()
    req = QNetworkRequest(QUrl(url))
    req.setRawHeader(b"User-Agent", USER_AGENT.encode())
    try:
        req.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                         QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy)
    except Exception:
        pass
    f = open(part, "wb")
    state = {"done": 0, "total": 0}
    loop = QEventLoop()
    rep = nam.get(req)

    def on_ready():
        data = rep.readAll().data()
        if data:
            f.write(data)
            state["done"] += len(data)

    def on_progress(rec, tot):
        state["total"] = max(0, int(tot))
        if progress:
            progress(state["done"], state["total"])

    def watchdog():
        if (feedback is not None and feedback.isCanceled()) or \
                (is_canceled is not None and is_canceled()):
            rep.abort()

    rep.readyRead.connect(on_ready)
    rep.downloadProgress.connect(on_progress)
    rep.finished.connect(loop.quit)
    timer = QTimer()
    timer.timeout.connect(watchdog)
    timer.start(250)
    if not rep.isFinished():
        loop.exec()
    timer.stop()
    on_ready()
    f.close()
    st = rep.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
    err = _code(rep.error())
    msg = rep.errorString()
    rep.deleteLater()
    try:
        st = int(st) if st is not None else None
    except (TypeError, ValueError):
        st = None
    if err != 0 or (st is not None and st >= 400):
        try:
            os.remove(part)
        except OSError:
            pass
        raise HttpError(msg or f"HTTP {st}", st)
    os.replace(part, path)
    return path


def exists(url, feedback=None):
    """True if a HEAD request succeeds, False on 403/404. Other failures raise."""
    if _HAVE_QGIS:
        req = QNetworkRequest(QUrl(url))
        req.setRawHeader(b"User-Agent", USER_AGENT.encode())
        br = QgsBlockingNetworkRequest()
        err = br.head(req, True, feedback)
        status = br.reply().attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        try:
            status = int(status) if status is not None else None
        except (TypeError, ValueError):
            status = None
        if status in (403, 404):
            return False
        if _code(err) != 0:
            raise HttpError(br.errorMessage() or "network error", status)
        return status is None or status < 400
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=60):
            return True
    except urllib.error.HTTPError as e:
        if e.code in (403, 404):
            return False
        raise HttpError(f"HTTP {e.code}", e.code)
    except Exception as e:
        raise HttpError(str(e))


def request_retry(url, params=None, data=None, feedback=None, tries=3, wait=5.0,
                  retry_status=(429, 500, 502, 503, 504), log=None):
    """request() with a few retries for busy servers."""
    last = None
    for i in range(tries):
        try:
            return request(url, params, data, feedback)
        except HttpError as e:
            last = e
            if feedback is not None and feedback.isCanceled():
                raise
            if e.status is not None and e.status not in retry_status:
                raise
            if i < tries - 1:
                if log:
                    log(f"    {e} from {urllib.parse.urlparse(url).netloc}; retrying in {wait:.0f} s")
                time.sleep(wait)
                wait *= 2
    raise last


def looks_like_tiff(b):
    return b[:4] in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
