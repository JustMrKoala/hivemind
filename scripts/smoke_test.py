import json
import os
import urllib.request

base = os.environ.get("REMOSPEAKER_SMOKE_URL", "http://127.0.0.1:18765")
password = os.environ.get("REMOSPEAKER_ADMIN_PASSWORD", "default")
print("index", urllib.request.urlopen(base + "/").status, len(urllib.request.urlopen(base + "/").read()))
print("css", urllib.request.urlopen(base + "/assets/app.css").status)
print("js", urllib.request.urlopen(base + "/assets/app.js").status)
req = urllib.request.Request(
    base + "/api/login",
    data=json.dumps({"password": password}).encode(),
    headers={"Content-Type": "application/json"},
)
token = json.loads(urllib.request.urlopen(req).read())["token"]
mp3 = b"ID3" + b"\x00" * 200
boundary = "----bound"
body = (
    (
        "--"
        + boundary
        + '\r\nContent-Disposition: form-data; name="file"; filename="beep.mp3"\r\nContent-Type: audio/mpeg\r\n\r\n'
    ).encode()
    + mp3
    + ("\r\n--" + boundary + "--\r\n").encode()
)
ureq = urllib.request.Request(
    base + "/api/upload",
    data=body,
    headers={
        "Authorization": "Bearer " + token,
        "Content-Type": "multipart/form-data; boundary=" + boundary,
    },
)
up = json.loads(urllib.request.urlopen(ureq).read())
print("upload", up)
preq = urllib.request.Request(
    base + "/api/play",
    data=json.dumps({"audio_id": up["id"]}).encode(),
    headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
)
print("play", json.loads(urllib.request.urlopen(preq).read()))
vreq = urllib.request.Request(
    base + "/api/volume",
    data=json.dumps({"volume": 55}).encode(),
    headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
)
print("volume", json.loads(urllib.request.urlopen(vreq).read()))
print("ok")
