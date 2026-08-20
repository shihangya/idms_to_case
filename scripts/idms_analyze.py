#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
 IDMS 问题单抓取脚本 (新华三 iDMS 缺陷管理系统)
 功能：复用带远程调试端口的已登录 Chrome，CDP 抓取问题单详情，保存为独立 UTF-8 txt。
 注：本脚本只负责抓取。用例由 AI 读取抓取 txt 后手工撰写，不使用脚本生成。
 用法：python idms_analyze.py <问题单完整URL 或 UUID> [--port 9222] [--out 目录] [--no-expand]
 依赖：仅 Python 标准库；本机装有 Chrome/Edge
"""
import base64, json, os, re, shutil, socket, struct, subprocess, sys, time
import urllib.request, urllib.parse
from datetime import datetime

# 默认输出目录：项目根/workdata/抓取内容（脚本位于项目根/scripts/ 下）
OUT_DEFAULT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        'workdata', '抓取内容')

class MinimalWebSocket:
    def __init__(self, url, timeout=10):
        m = re.match(r"ws://([^:/]+):(\d+)(/.*)?$", url)
        if not m:
            raise ValueError("无法解析 WebSocket url: " + url)
        host, port, path = m.group(1), int(m.group(2)), m.group(3) or "/"
        self._sock = socket.create_connection((host, port), timeout=timeout)
        self._sock.setblocking(True)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\n"
               "Upgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
        self._sock.sendall(req.encode())
        resp = b""
        while b"\r\n\r\n" not in resp:
            resp += self._sock.recv(4096)
        if b"101" not in resp.split(b"\r\n", 1)[0]:
            raise RuntimeError("WebSocket 握手失败: " + repr(resp[:200]))

    def send_text(self, text):
        payload = text.encode("utf-8")
        header = bytearray()
        mask = os.urandom(4)
        header.append(0x81)
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header += struct.pack(">H", length)
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", length)
        header += mask
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self._sock.sendall(bytes(header) + masked)

    def recv_text(self, timeout=None):
        self._sock.settimeout(timeout)
        head = self._read_exact(2)
        b0, b1 = head[0], head[1]
        opcode = b0 & 0x0F
        length = b1 & 0x7F
        masked = bool(b1 & 0x80)
        if length == 126:
            length = struct.unpack(">H", self._read_exact(2))[0]
        elif length == 127:
            length = struct.unpack(">Q", self._read_exact(8))[0]
        if masked:
            mask = self._read_exact(4)
        payload = self._read_exact(length)
        if masked:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        if opcode == 1:
            return payload.decode("utf-8")
        if opcode == 8:
            raise ConnectionError("WebSocket 已关闭")
        return None

    def _read_exact(self, n):
        data = b""
        while len(data) < n:
            chunk = self._sock.recv(n - len(data))
            if not chunk:
                raise ConnectionError("连接已断开")
            data += chunk
        return data

    def close(self):
        try:
            self._sock.close()
        except Exception:
            pass

def http_json(url, timeout=10):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))

def find_browser():
    candidates = [
        os.path.join(os.environ.get("ProgramFiles", ""), "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(os.environ.get("ProgramFiles(x86)", ""), "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(os.environ.get("ProgramFiles", ""), "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(os.environ.get("ProgramFiles(x86)", ""), "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "Edge", "Application", "msedge.exe"),
    ]
    for c in candidates:
        if os.path.exists(c):
            return c
    p = shutil.which("chrome") or shutil.which("msedge")
    if p:
        return p
    raise RuntimeError("未找到 Chrome/Edge。")

def open_new_tab(port, url):
    newurl = "http://127.0.0.1:%d/json/new?%s" % (port, urllib.parse.quote(url, safe=""))
    req = urllib.request.Request(newurl, method="PUT")
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))

def close_tab(port, tab_id):
    """关闭指定标签页，避免占用 Chrome 内存。tab_id 来自 open_new_tab 返回值的 'id'。"""
    try:
        url = "http://127.0.0.1:%d/json/close/%s" % (port, urllib.parse.quote(tab_id, safe=""))
        with urllib.request.urlopen(url, timeout=10) as r:
            r.read()
        print("[关闭] 已关闭标签页 %s" % tab_id)
    except Exception as e:
        print("[提醒] 关闭标签页失败(可忽略): %s" % e)

class CdpSession:
    def __init__(self, ws_url):
        self._ws = MinimalWebSocket(ws_url)

    def eval(self, expression, rid=2):
        req = {"id": rid, "method": "Runtime.evaluate",
               "params": {"expression": expression, "returnByValue": True}}
        self._ws.send_text(json.dumps(req))
        for _ in range(80):
            txt = self._ws.recv_text(timeout=5)
            if not txt:
                continue
            d = json.loads(txt)
            if d.get("id") == rid:
                return d["result"]["result"].get("value")
        return None

    def close(self):
        self._ws.close()

EXTRACT_JS = r"""
(function(){
  var body = document.body ? document.body.innerText : '';
  var iframes = Array.prototype.slice.call(document.querySelectorAll('iframe[id^=baidu_editor], iframe'));
  var editors = {};
  for (var i=0;i<iframes.length;i++) {
    var d = null; try { d = iframes[i].contentDocument; } catch(e) {}
    var txt = d && d.body ? d.body.innerText : '';
    if (txt) editors[iframes[i].id || ('iframe_'+i)] = txt;
  }
  return { url: location.href, title: document.title, text: body, editors: editors };
})()
"""

def grab(text, key):
    m = re.search(re.escape(key) + r"\s*[:：]?\s*([^\t\r\n]+)", text)
    return m.group(1).strip() if m else None

def parse_defect(text):
    return {
        "问题单号": grab(text, "问题单号"),
        "当前处理者": grab(text, "当前处理者"),
        "简要描述": grab(text, "简要描述"),
        "当前步骤": grab(text, "当前步骤"),
        "上次提交时间": grab(text, "上次提交时间"),
        "提交人": grab(text, "NotesID") or grab(text, "中文姓名"),
        "产品/技术": grab(text, "产品/技术"),
        "路标版本": grab(text, "路标版本"),
        "基线版本": grab(text, "基线版本-子版本"),
        "严重程度": grab(text, "严重程度"),
        "可否重现": grab(text, "可否重现"),
    }

def main():
    argv = sys.argv[1:]
    port = 9222
    out_dir = OUT_DEFAULT
    do_expand = True
    target = None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--port":
            port = int(argv[i + 1]); i += 2
        elif a == "--out":
            out_dir = argv[i + 1]; i += 2
        elif a == "--no-expand":
            do_expand = False; i += 1
        else:
            target = a; i += 1
    if not target:
        print("用法：python idms_analyze.py <问题单完整URL 或 UUID> [--port N] [--out 目录] [--no-expand]")
        sys.exit(1)

    if target.lower().startswith("http"):
        m = re.search(r"defectdetail%2Fdefault%2F([0-9a-fA-F-]+)", target)
        if m:
            uuid = m.group(1)
            detail_url = f"https://idms.h3c.com/defectdetail/default/{uuid}?d=58601"
        else:
            detail_url = target
    else:
        detail_url = f"https://idms.h3c.com/defectdetail/default/{target}?d=58601"

    os.makedirs(out_dir, exist_ok=True)
    out_dir = os.path.abspath(out_dir)
    print("[目标]", detail_url)
    print("[输出]", out_dir)

    try:
        http_json(f"http://127.0.0.1:{port}/json/version", timeout=3)
    except Exception:
        chrome = find_browser()
        print("[启动] 独立 Chrome:", chrome)
        subprocess.Popen([
            chrome, f"--remote-debugging-port={port}",
            "--user-data-dir=" + os.path.join(os.environ.get("TEMP", "."), "dsh-idms-profile-py"),
            "--no-first-run", "--no-default-browser-check", "--new-window", detail_url,
        ])
        ok = False
        for _ in range(30):
            time.sleep(0.5)
            try:
                http_json(f"http://127.0.0.1:{port}/json/version", timeout=2)
                ok = True
                break
            except Exception:
                pass
        if not ok:
            sys.exit("Chrome 调试端口未就绪。")
        print("[提示] 请在弹窗中登录 iDMS 账号后，回到本窗口按回车...")
        input("按回车继续抓取 ...")

    print("[打开] 新标签页...")
    tab = open_new_tab(port, detail_url)
    tab_id = tab.get("id")
    try:
        time.sleep(7)
        sess = CdpSession(tab["webSocketDebuggerUrl"])
        if do_expand:
            print("[展开] 点击『全部展开』...")
            sess.eval("""(function(){var es=document.querySelectorAll('a,button,span,div');
              for(var i=0;i<es.length;i++){var t=(es[i].innerText||'').trim();
              if(t==='全部展开'){es[i].click();return 'clicked';}}return 'not-found';})()""", 2)
            time.sleep(3)
        print("[抓取] 读取页面与富文本...")
        data = sess.eval(EXTRACT_JS, 3)
        sess.close()
        if not data:
            sys.exit("未能抓取到页面内容（可能未登录或页面未加载）。")

        text = data.get("text") or ""
        info = parse_defect(text)
        bid = info.get("问题单号") or "unknown"
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        raw_path = os.path.join(out_dir, f"问题单_{bid}_{ts}.txt")
        with open(raw_path, "w", encoding="utf-8") as f:
            f.write(f"URL: {data.get('url')}\nTITLE: {data.get('title')}\n\n")
            f.write("===== 页面文本 =====\n")
            f.write(text)
            f.write("\n\n===== 富文本编辑器(详细描述等) =====\n")
            for k, v in (data.get("editors") or {}).items():
                f.write(f"\n----- {k} -----\n{v}\n")
        print("[已保存]", raw_path)
        print("===== 问题单关键信息 =====")
        for k in ["问题单号", "简要描述", "严重程度", "可否重现", "当前步骤", "提交人", "产品/技术", "路标版本", "基线版本"]:
            if info.get(k):
                print(k, ":", info[k])
    finally:
        # 无论成功与否都关闭本次打开的标签页，释放内存
        if tab_id:
            close_tab(port, tab_id)

if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("\n[错误]", e, file=sys.stderr)
        sys.exit(1)