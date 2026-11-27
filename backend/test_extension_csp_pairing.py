import os
import re
import sys
import json
import time
import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
EXT_DIR = os.path.abspath(os.path.join(BASE_DIR, "..", "extension"))
BASE_URL = "http://127.0.0.1:5000"
HEADERS = {"Content-Type": "application/json"}

print("=" * 60)
print("TEST 1: STATIC CSP & MV3 COMPLIANCE AUDIT")
print("=" * 60)

popup_html_path = os.path.join(EXT_DIR, "popup.html")
popup_js_path = os.path.join(EXT_DIR, "popup.js")
manifest_path = os.path.join(EXT_DIR, "manifest.json")

assert os.path.exists(popup_html_path), "popup.html not found!"
assert os.path.exists(popup_js_path), "popup.js not found!"
assert os.path.exists(manifest_path), "manifest.json not found!"

# Check popup.html
with open(popup_html_path, "r", encoding="utf-8") as f:
    html_content = f.read()

# 1. No inline script body
inline_scripts = re.findall(r'<script(?![^>]*src=)[^>]*>(.*?)</script>', html_content, re.DOTALL | re.IGNORECASE)
for s in inline_scripts:
    if s.strip():
        print(f"FAILED: Found inline script body: {s[:50]}...")
        sys.exit(1)
print("PASS: No inline script bodies in popup.html.")

# 2. Check script src
script_srcs = re.findall(r'<script[^>]*src=[\'"]([^\'"]+)[\'"]', html_content, re.IGNORECASE)
print(f"INFO: Script src found in popup.html: {script_srcs}")
assert "popup.js" in script_srcs, "popup.js not referenced via src in popup.html!"
print("PASS: <script src=\"popup.js\"></script> correctly referenced.")

# 3. Check inline event handlers (on*)
on_handlers = re.findall(r'\s(on[a-zA-Z]+)\s*=', html_content, re.IGNORECASE)
if on_handlers:
    print(f"FAILED: Found inline event handlers: {on_handlers}")
    sys.exit(1)
print("PASS: Zero inline event handlers (onclick, onload, etc.) found in popup.html.")

# Check manifest.json
with open(manifest_path, "r", encoding="utf-8") as f:
    manifest = json.load(f)

assert manifest.get("manifest_version") == 3, "Manifest version must be 3!"
if "content_security_policy" in manifest:
    csp = manifest["content_security_policy"]
    assert "unsafe-inline" not in str(csp), "unsafe-inline found in CSP!"
    assert "unsafe-eval" not in str(csp), "unsafe-eval found in CSP!"
print("PASS: manifest.json is valid Manifest V3 without unsafe-inline or unsafe-eval.")

# Check popup.js
with open(popup_js_path, "r", encoding="utf-8") as f:
    js_content = f.read()

assert "eval(" not in js_content, "eval() found in popup.js!"
assert "new Function(" not in js_content, "new Function() found in popup.js!"
assert "/api/pairing/confirm" in js_content, "Missing /api/pairing/confirm in popup.js"
assert "/api/device/ping" in js_content, "Missing /api/device/ping in popup.js"
assert "/api/device/session" in js_content, "Missing /api/device/session in popup.js"
assert "chrome.storage.local" in js_content, "Missing chrome.storage.local in popup.js"
assert "chrome.storage.sync" in js_content, "Missing chrome.storage.sync in popup.js"
assert "loadConfig" in js_content, "Missing loadConfig in popup.js"
assert "saveConfig" in js_content, "Missing saveConfig in popup.js"
print("PASS: popup.js contains all required functions and no unsafe constructs.")

print("\n" + "=" * 60)
print("TEST 2: END-TO-END PAIRING & TOKEN VERIFICATION")
print("=" * 60)

# Register & Login parent
email = f"parent_csp_{int(time.time() * 1000)}@example.com"
r_reg = requests.post(f"{BASE_URL}/api/auth/register",
                      json={"name": "CSP Parent", "email": email, "password": "Test1234!", "role": "parent"},
                      headers=HEADERS)
assert r_reg.status_code == 201, f"Registration failed: {r_reg.text}"

s = requests.Session()
r_login = s.post(f"{BASE_URL}/api/auth/login",
                 json={"email": email, "password": "Test1234!"},
                 headers=HEADERS)
assert r_login.status_code == 200, f"Login failed: {r_login.text}"
print("PASS: Parent registered and authenticated via session.")

# Create child
r_child = s.post(f"{BASE_URL}/api/parental/children",
                 json={"name": "Aarav", "age": 13, "gender": "M"},
                 headers=HEADERS)
assert r_child.status_code == 201, f"Create child failed: {r_child.text}"
child_id = r_child.json()["child_id"]
child_name = "Aarav"
print(f"PASS: Created child '{child_name}' (ID: {child_id})")

# Generate 6-digit pairing code (parent action)
r_gen = s.post(f"{BASE_URL}/api/pairing/generate",
               json={"child_id": child_id, "device_name": f"{child_name}'s Laptop", "device_type": "laptop"},
               headers=HEADERS)
assert r_gen.status_code == 201, f"Generate code failed: {r_gen.text}"
code = r_gen.json()["code"]
print(f"PASS: Generated 6-digit pairing code: {code} (expires in {r_gen.json()['expires_in']}s)")

# Emulate Chrome Extension claiming the code (unauthenticated device action)
r_conf = requests.post(f"{BASE_URL}/api/pairing/confirm",
                       json={
                           "code": code,
                           "device_name": "Laptop Browser",
                           "device_uuid": f"LAPTOP-EXT-{int(time.time())}",
                           "os_version": "Windows 11 / Chrome 120"
                       },
                       headers=HEADERS)
assert r_conf.status_code == 200, f"Pairing confirmation failed: {r_conf.text}"
conf_data = r_conf.json()
device_token = conf_data["device_token"]
device_id = conf_data["device_id"]
print(f"PASS: Pairing confirmed! Device ID: {device_id}, Device Token: {device_token}")
assert device_token.startswith("SS-"), f"Unexpected token format: {device_token}"

# Emulate Extension Ping with X-Device-Token
r_ping = requests.post(f"{BASE_URL}/api/device/ping",
                       json={"battery": 100, "active_app": "Chrome Extension", "screen_on": True},
                       headers={"Content-Type": "application/json", "X-Device-Token": device_token})
assert r_ping.status_code == 200, f"Ping failed: {r_ping.text}"
print(f"PASS: /api/device/ping succeeded: {r_ping.json()}")

# Emulate Extension Sending Test Session
r_sess = requests.post(f"{BASE_URL}/api/device/session",
                       json={
                           "app_name": "github.com",
                           "category": "Productivity",
                           "duration": 5.0,
                           "source": "extension_test"
                       },
                       headers={"Content-Type": "application/json", "X-Device-Token": device_token})
assert r_sess.status_code in (200, 201), f"Session reporting failed: {r_sess.text}"
print(f"PASS: /api/device/session recorded telemetry successfully.")

# Check Parent Dashboard reflects the paired device
r_parental = s.get(f"{BASE_URL}/api/parental", headers=HEADERS)
assert r_parental.status_code == 200, f"Parental dashboard fetch failed: {r_parental.text}"
parental_data = r_parental.json()

dev_found = False
for child in parental_data.get("children", []):
    for dev in child.get("devices", []):
        if dev["id"] == device_id or dev["device_token"] == device_token:
            dev_found = True
            print(f"PASS: Paired laptop device found in parent dashboard: '{dev['device_name']}' (ID: {dev['id']}, Child ID: {dev.get('child_id')}, Online: {dev.get('online')})")
            break
assert dev_found, "Device not found in parent dashboard under child!"

print("\n" + "=" * 60)
print("ALL TESTS PASSED: Chrome Extension CSP fix is verified working end-to-end!")
print("=" * 60)
