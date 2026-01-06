from __future__ import annotations

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from typing import Dict, Set, Optional
import json
import time

app = FastAPI()


# =========================
# 1) Room / Connection Hub
# =========================
class RoomHub:
    """In-memory room hub (single instance)."""

    def __init__(self) -> None:
        self.rooms: Dict[str, Set[WebSocket]] = {}           # room_id -> sockets
        self.names: Dict[WebSocket, str] = {}                # socket -> username
        self.joined: Dict[WebSocket, str] = {}               # socket -> room_id

    def room_exists(self, room_id: str) -> bool:
        return room_id in self.rooms

    def get_room_members(self, room_id: str) -> int:
        return len(self.rooms.get(room_id, set()))

    async def connect(self, ws: WebSocket):
        await ws.accept()

    async def join(self, ws: WebSocket, room_id: str, username: str):
        room_id = room_id[:64]
        username = username[:32].strip() or "익명"

        # leave previous room if joined
        if ws in self.joined:
            await self.leave(ws, notify=False)

        self.rooms.setdefault(room_id, set()).add(ws)
        self.names[ws] = username
        self.joined[ws] = room_id

        # notify room
        await self.broadcast(room_id, {
            "type": "system",
            "text": f"{username}님이 입장했습니다.",
            "ts": time.time(),
        })

        # send room snapshot to joiner
        await self.send(ws, {
            "type": "joined",
            "room_id": room_id,
            "username": username,
            "member_count": self.get_room_members(room_id),
            "ts": time.time(),
        })

        # update member count to room
        await self.broadcast(room_id, {
            "type": "presence",
            "room_id": room_id,
            "member_count": self.get_room_members(room_id),
            "ts": time.time(),
        })

    async def leave(self, ws: WebSocket, notify: bool = True):
        room_id = self.joined.get(ws)
        if not room_id:
            return
        username = self.names.get(ws, "익명")

        if room_id in self.rooms:
            self.rooms[room_id].discard(ws)
            if len(self.rooms[room_id]) == 0:
                # optional: delete empty room to keep memory clean
                del self.rooms[room_id]

        self.joined.pop(ws, None)
        self.names.pop(ws, None)

        if notify and room_id:
            await self.broadcast(room_id, {
                "type": "system",
                "text": f"{username}님이 나갔습니다.",
                "ts": time.time(),
            })
            # update member count to room (if room still exists)
            if room_id in self.rooms:
                await self.broadcast(room_id, {
                    "type": "presence",
                    "room_id": room_id,
                    "member_count": self.get_room_members(room_id),
                    "ts": time.time(),
                })

    async def disconnect(self, ws: WebSocket):
        # treat as leave
        await self.leave(ws, notify=True)

    async def send(self, ws: WebSocket, payload: dict):
        try:
            await ws.send_text(json.dumps(payload, ensure_ascii=False))
        except Exception:
            pass

    async def broadcast(self, room_id: str, payload: dict):
        sockets = list(self.rooms.get(room_id, set()))
        dead: list[WebSocket] = []
        for s in sockets:
            try:
                await s.send_text(json.dumps(payload, ensure_ascii=False))
            except Exception:
                dead.append(s)

        # cleanup dead
        for s in dead:
            try:
                await self.disconnect(s)
            except Exception:
                pass

    async def message(self, ws: WebSocket, text: str):
        room_id = self.joined.get(ws)
        if not room_id:
            await self.send(ws, {"type": "error", "text": "방에 먼저 입장해주세요."})
            return
        username = self.names.get(ws, "익명")
        text = (text or "").strip()
        if not text:
            return
        if len(text) > 1000:
            text = text[:1000] + "…"

        await self.broadcast(room_id, {
            "type": "chat",
            "from": username,
            "text": text,
            "ts": time.time(),
        })


hub = RoomHub()


# =========================
# 2) Rooms list (UI)
# =========================
# 원하는 만큼 추가/수정 가능
ROOMS = [
    {"id": "room_newbie", "title": "검수 초보 질문방", "desc": "처음 시작하는 분들 질문/답변"},
    {"id": "room_price", "title": "가격/혜택 검수방", "desc": "쿠폰/혜택가/배송비/변동 이슈"},
    {"id": "room_name", "title": "상품명/옵션 검수방", "desc": "브랜드/모델/규격/구성 검수"},
    {"id": "room_evidence", "title": "증빙/리포트 방", "desc": "스크린샷/기록/템플릿 공유"},
    {"id": "room_notice", "title": "공지/업데이트 방", "desc": "가이드 업데이트/공지 모음"},
]


# =========================
# 3) Single-page Kakao-like UI
# =========================
HTML = f"""
<!doctype html>
<html lang="ko">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>검수 톡방</title>
  <style>
    :root {{
      --bg: #e7ebf2;
      --card: #ffffff;
      --line: rgba(0,0,0,.08);
      --text: #121212;
      --muted: rgba(0,0,0,.55);
      --kakao: #fae100;
      --kakao-dark: #3c1e1e;
      --me: #fae100;
      --bubble: #fff;
      --shadow: 0 14px 35px rgba(0,0,0,.18);
      --radius: 18px;
    }}
    * {{ box-sizing: border-box; }}
    html, body {{ height: 100%; }}
    body {{
      margin: 0;
      font-family: system-ui, -apple-system, "Noto Sans KR", Segoe UI, Roboto, Arial, sans-serif;
      background: var(--bg);
      color: var(--text);
      display:flex;
      align-items:center;
      justify-content:center;
      padding: 16px;
    }}
    .app {{
      width: min(980px, 96vw);
      height: min(720px, 92vh);
      background: var(--card);
      border-radius: var(--radius);
      box-shadow: var(--shadow);
      overflow: hidden;
      display: grid;
      grid-template-columns: 360px 1fr;
      border: 1px solid rgba(255,255,255,.5);
    }}
    /* Left: room list */
    .sidebar {{
      border-right: 1px solid var(--line);
      background: linear-gradient(180deg, #fff 0%, #fafafa 100%);
      display:flex;
      flex-direction: column;
      min-width: 320px;
    }}
    .side-top {{
      padding: 14px 16px;
      display:flex;
      align-items:center;
      justify-content: space-between;
      border-bottom: 1px solid var(--line);
      background: #fff;
    }}
    .brand {{
      display:flex;
      align-items:center;
      gap:10px;
      font-weight: 900;
    }}
    .logo {{
      width: 34px; height: 34px;
      border-radius: 10px;
      background: var(--kakao);
      display:grid;
      place-items:center;
      color: var(--kakao-dark);
      font-weight: 900;
      border: 1px solid rgba(0,0,0,.08);
    }}
    .me-pill {{
      font-size: 12px;
      color: var(--muted);
      display:flex;
      gap:8px;
      align-items:center;
    }}
    .pill {{
      padding: 6px 10px;
      border: 1px solid var(--line);
      border-radius: 999px;
      background: #fff;
      cursor:pointer;
      user-select:none;
    }}
    .pill:hover {{ background: #f5f5f5; }}

    .room-list {{
      padding: 10px 10px 12px 10px;
      overflow:auto;
      flex: 1;
    }}
    .room {{
      padding: 12px 12px;
      border: 1px solid var(--line);
      border-radius: 14px;
      background: #fff;
      margin: 10px 6px;
      cursor:pointer;
      transition: transform .06s ease, box-shadow .06s ease;
    }}
    .room:hover {{
      transform: translateY(-1px);
      box-shadow: 0 10px 18px rgba(0,0,0,.10);
    }}
    .room.active {{
      outline: 2px solid rgba(250,225,0,.55);
      border-color: rgba(250,225,0,.6);
    }}
    .room-title {{
      font-weight: 900;
      margin-bottom: 4px;
    }}
    .room-desc {{
      font-size: 12px;
      color: var(--muted);
      line-height: 1.25;
    }}
    .room-meta {{
      margin-top: 10px;
      display:flex;
      align-items:center;
      justify-content: space-between;
      font-size: 12px;
      color: var(--muted);
    }}
    .badge {{
      padding: 4px 8px;
      border-radius: 999px;
      background: rgba(0,0,0,.04);
      border: 1px solid var(--line);
    }}

    /* Right: chat */
    .main {{
      display:flex;
      flex-direction: column;
      min-height: 0;
      background: linear-gradient(180deg, #dfe7f3 0%, #e7ebf2 100%);
    }}
    .topbar {{
      flex: 0 0 auto;
      padding: 12px 14px;
      display:flex;
      align-items:center;
      justify-content: space-between;
      border-bottom: 1px solid rgba(0,0,0,.08);
      background: rgba(255,255,255,.65);
      backdrop-filter: blur(10px);
    }}
    .room-header {{
      display:flex;
      flex-direction: column;
      gap: 2px;
    }}
    .room-header .title {{
      font-weight: 900;
      font-size: 15px;
    }}
    .room-header .sub {{
      font-size: 12px;
      color: var(--muted);
    }}
    .actions {{
      display:flex;
      gap:10px;
      align-items:center;
    }}
    .btn {{
      border: 1px solid rgba(0,0,0,.10);
      background: rgba(255,255,255,.85);
      padding: 9px 12px;
      border-radius: 12px;
      cursor:pointer;
      font-weight: 800;
      font-size: 13px;
      user-select:none;
    }}
    .btn:hover {{ background: #fff; }}
    .btn.warn {{
      background: rgba(255,255,255,.85);
    }}

    .chat {{
      flex: 1;
      min-height: 0;
      overflow: auto;
      padding: 14px 14px 8px 14px;
    }}
    .sys {{
      text-align:center;
      color: rgba(0,0,0,.55);
      font-size: 12px;
      margin: 10px 0;
    }}
    .row {{
      display:flex;
      gap: 8px;
      margin: 8px 0;
      align-items:flex-end;
    }}
    .row.me {{
      justify-content: flex-end;
    }}
    .bubble {{
      max-width: min(520px, 78%);
      padding: 10px 12px;
      border-radius: 16px;
      border: 1px solid rgba(0,0,0,.08);
      background: var(--bubble);
      line-height: 1.28;
      white-space: pre-wrap;
      font-size: 14px;
    }}
    .bubble.me {{
      background: var(--me);
      border-color: rgba(0,0,0,.10);
    }}
    .meta {{
      font-size: 11px;
      color: rgba(0,0,0,.55);
      margin: 0 4px 2px 4px;
    }}
    .name {{
      font-weight: 900;
      margin-bottom: 4px;
      font-size: 12px;
      color: rgba(0,0,0,.70);
    }}
    .time {{
      font-size: 11px;
      color: rgba(0,0,0,.45);
      margin: 0 4px;
      white-space: nowrap;
    }}

    .composer {{
      flex: 0 0 auto;
      padding: 10px 12px;
      display:flex;
      gap: 10px;
      border-top: 1px solid rgba(0,0,0,.08);
      background: rgba(255,255,255,.78);
      backdrop-filter: blur(10px);
    }}
    .input {{
      flex: 1;
      border: 1px solid rgba(0,0,0,.10);
      border-radius: 14px;
      padding: 12px 12px;
      font-size: 14px;
      outline: none;
    }}
    .send {{
      border: 0;
      border-radius: 14px;
      padding: 12px 14px;
      font-weight: 900;
      cursor:pointer;
      background: #111;
      color: #fff;
    }}
    .send:disabled {{
      opacity: .45;
      cursor:not-allowed;
    }}

    /* Modal: name prompt */
    .overlay {{
      position: fixed;
      inset: 0;
      background: rgba(0,0,0,.35);
      display:none;
      align-items:center;
      justify-content:center;
      padding: 16px;
    }}
    .overlay.show {{ display:flex; }}
    .modal {{
      width: min(420px, 92vw);
      background: #fff;
      border-radius: 18px;
      box-shadow: var(--shadow);
      overflow:hidden;
      border: 1px solid rgba(255,255,255,.5);
    }}
    .modal-head {{
      background: var(--kakao);
      color: var(--kakao-dark);
      font-weight: 900;
      padding: 12px 14px;
    }}
    .modal-body {{
      padding: 14px;
      display:flex;
      flex-direction: column;
      gap: 10px;
    }}
    .modal-label {{
      font-size: 13px;
      color: rgba(0,0,0,.70);
      line-height: 1.35;
    }}
    .modal-input {{
      border: 1px solid rgba(0,0,0,.12);
      border-radius: 14px;
      padding: 12px 12px;
      font-size: 14px;
      outline: none;
    }}
    .modal-actions {{
      display:flex;
      gap: 10px;
      justify-content:flex-end;
      margin-top: 6px;
    }}
    .modal-btn {{
      border: 1px solid rgba(0,0,0,.10);
      background: #fff;
      padding: 10px 12px;
      border-radius: 12px;
      cursor:pointer;
      font-weight: 900;
    }}
    .modal-btn.primary {{
      background: #111;
      color:#fff;
      border-color: #111;
    }}

    @media (max-width: 860px) {{
      .app {{
        grid-template-columns: 1fr;
      }}
      .sidebar {{
        display:none;
      }}
    }}
  </style>
</head>
<body>
  <div class="app">
    <aside class="sidebar">
      <div class="side-top">
        <div class="brand">
          <div class="logo">톡</div>
          <div>
            <div>검수 톡방</div>
            <div style="font-size:12px;color:rgba(0,0,0,.55);margin-top:2px;">방 선택 후 채팅</div>
          </div>
        </div>
        <div class="me-pill">
          <div class="pill" id="changeNameBtn">이름 변경</div>
        </div>
      </div>

      <div class="room-list" id="roomList"></div>
    </aside>

    <main class="main">
      <div class="topbar">
        <div class="room-header">
          <div class="title" id="roomTitle">방을 선택하세요</div>
          <div class="sub" id="roomSub">왼쪽에서 검수 톡방을 클릭하면 입장할 수 있어요.</div>
        </div>
        <div class="actions">
          <div class="btn warn" id="leaveBtn" title="현재 방 나가기">나가기</div>
        </div>
      </div>

      <div class="chat" id="chat"></div>

      <div class="composer">
        <input class="input" id="msgInput" placeholder="메시지 입력…" autocomplete="off" />
        <button class="send" id="sendBtn">전송</button>
      </div>
    </main>
  </div>

  <!-- Name Prompt Modal -->
  <div class="overlay" id="nameOverlay">
    <div class="modal">
      <div class="modal-head">처음 오셨네요 👋</div>
      <div class="modal-body">
        <div class="modal-label">
          사용할 <b>이름(닉네임)</b>을 입력해 주세요.<br/>
          이 이름으로 방에서 활동합니다.
        </div>
        <input class="modal-input" id="nameInput" placeholder="예: 석주 / QA초보 / lagreo" maxlength="32" />
        <div class="modal-actions">
          <button class="modal-btn" id="cancelNameBtn">취소</button>
          <button class="modal-btn primary" id="saveNameBtn">확인</button>
        </div>
      </div>
    </div>
  </div>

<script>
  const ROOMS = {json.dumps(ROOMS, ensure_ascii=False)};
  const roomList = document.getElementById("roomList");
  const chat = document.getElementById("chat");
  const roomTitle = document.getElementById("roomTitle");
  const roomSub = document.getElementById("roomSub");
  const msgInput = document.getElementById("msgInput");
  const sendBtn = document.getElementById("sendBtn");
  const leaveBtn = document.getElementById("leaveBtn");

  const nameOverlay = document.getElementById("nameOverlay");
  const nameInput = document.getElementById("nameInput");
  const saveNameBtn = document.getElementById("saveNameBtn");
  const cancelNameBtn = document.getElementById("cancelNameBtn");
  const changeNameBtn = document.getElementById("changeNameBtn");

  // username stored per tab
  function getName() {{
    return sessionStorage.getItem("qa_username") || "";
  }}
  function setName(v) {{
    sessionStorage.setItem("qa_username", v);
  }}

  // room state
  let activeRoomId = null;
  let activeRoom = null;

  // websocket
  const wsProto = (location.protocol === "https:") ? "wss" : "ws";
  const ws = new WebSocket(`${{wsProto}}://${{location.host}}/ws`);

  function pad2(n) {{
    return String(n).padStart(2, "0");
  }}
  function fmtTime(ts) {{
    const d = new Date(ts * 1000);
    return `${{pad2(d.getHours())}}:${{pad2(d.getMinutes())}}`;
  }}

  function addSystem(text) {{
    const div = document.createElement("div");
    div.className = "sys";
    div.textContent = text;
    chat.appendChild(div);
    chat.scrollTop = chat.scrollHeight;
  }}

  function addChat(from, text, ts, isMe) {{
    const row = document.createElement("div");
    row.className = "row" + (isMe ? " me" : "");

    const bubble = document.createElement("div");
    bubble.className = "bubble" + (isMe ? " me" : "");

    if(!isMe) {{
      const name = document.createElement("div");
      name.className = "name";
      name.textContent = from;
      bubble.appendChild(name);
    }}

    const msg = document.createElement("div");
    msg.textContent = text;
    bubble.appendChild(msg);

    row.appendChild(bubble);

    const t = document.createElement("div");
    t.className = "time";
    t.textContent = fmtTime(ts || (Date.now()/1000));
    row.appendChild(t);

    chat.appendChild(row);
    chat.scrollTop = chat.scrollHeight;
  }}

  function renderRooms() {{
    roomList.innerHTML = "";
    ROOMS.forEach(r => {{
      const el = document.createElement("div");
      el.className = "room" + (r.id === activeRoomId ? " active" : "");
      el.innerHTML = `
        <div class="room-title">${{r.title}}</div>
        <div class="room-desc">${{r.desc}}</div>
        <div class="room-meta">
          <span class="badge" id="badge-${{r.id}}">접속 0</span>
          <span>입장하기 →</span>
        </div>
      `;
      el.onclick = () => enterRoomFlow(r.id);
      roomList.appendChild(el);
    }});
  }}

  function setHeader(room, memberCount) {{
    if(!room) {{
      roomTitle.textContent = "방을 선택하세요";
      roomSub.textContent = "왼쪽에서 검수 톡방을 클릭하면 입장할 수 있어요.";
      return;
    }}
    roomTitle.textContent = room.title;
    roomSub.textContent = `${{room.desc}} · 접속 ${{memberCount ?? 0}}명`;
  }}

  function showNamePrompt(prefill="") {{
    nameOverlay.classList.add("show");
    nameInput.value = prefill || "";
    setTimeout(() => nameInput.focus(), 50);
  }}
  function hideNamePrompt() {{
    nameOverlay.classList.remove("show");
  }}

  // enter room flow: require name first
  function enterRoomFlow(roomId) {{
    const name = getName().trim();
    activeRoomId = roomId;
    activeRoom = ROOMS.find(x => x.id === roomId) || null;
    renderRooms();

    if(!name) {{
      showNamePrompt("");
      return;
    }}
    joinRoom(roomId, name);
  }}

  function joinRoom(roomId, username) {{
    if(ws.readyState !== 1) {{
      addSystem("[연결 중] 잠시만…");
      return;
    }}
    chat.innerHTML = "";
    setHeader(activeRoom, 0);
    ws.send(JSON.stringify({{type:"join", room_id: roomId, username}}));
  }}

  function leaveRoom() {{
    if(ws.readyState !== 1) return;
    ws.send(JSON.stringify({{type:"leave"}}));
    activeRoomId = null;
    activeRoom = null;
    renderRooms();
    chat.innerHTML = "";
    setHeader(null, 0);
    addSystem("방을 선택해주세요.");
  }}

  function sendMessage() {{
    const text = (msgInput.value || "").trim();
    if(!text) return;
    if(ws.readyState !== 1) {{
      addSystem("[연결 끊김] 새로고침 해주세요.");
      return;
    }}
    ws.send(JSON.stringify({{type:"chat", text}}));
    msgInput.value = "";
  }}

  // UI events
  sendBtn.onclick = () => sendMessage();
  msgInput.addEventListener("keydown", (e) => {{
    if(e.key === "Enter") sendMessage();
  }});
  leaveBtn.onclick = () => leaveRoom();

  changeNameBtn.onclick = () => {{
    // allow rename anytime
    showNamePrompt(getName());
  }};

  saveNameBtn.onclick = () => {{
    const nm = (nameInput.value || "").trim();
    if(!nm) return;
    setName(nm);
    hideNamePrompt();
    if(activeRoomId) {{
      joinRoom(activeRoomId, nm);
    }}
  }};

  cancelNameBtn.onclick = () => {{
    hideNamePrompt();
    // if they were trying to enter a room but canceled, reset selection
    if(activeRoomId && !getName()) {{
      activeRoomId = null;
      activeRoom = null;
      renderRooms();
      setHeader(null, 0);
    }}
  }};

  // websocket events
  ws.onopen = () => {{
    renderRooms();
    addSystem("연결되었습니다. 방을 선택해 주세요.");
    // ask server for presence snapshot
    ws.send(JSON.stringify({{type:"rooms_snapshot"}}));
  }};

  ws.onmessage = (ev) => {{
    let msg = null;
    try {{ msg = JSON.parse(ev.data); }} catch {{ return; }}

    if(msg.type === "joined") {{
      // joined current room
      setHeader(activeRoom, msg.member_count);
      addSystem("입장 완료. 채팅을 시작하세요!");
      // refresh room counts
      ws.send(JSON.stringify({{type:"rooms_snapshot"}}));
      return;
    }}

    if(msg.type === "system") {{
      addSystem(msg.text);
      return;
    }}

    if(msg.type === "presence") {{
      // update header if same room
      if(activeRoomId && msg.room_id === activeRoomId) {{
        setHeader(activeRoom, msg.member_count);
      }}
      return;
    }}

    if(msg.type === "rooms_snapshot") {{
      // update badges
      (msg.rooms || []).forEach(r => {{
        const b = document.getElementById(`badge-${{r.room_id}}`);
        if(b) b.textContent = `접속 ${{r.member_count}}`;
      }});
      return;
    }}

    if(msg.type === "chat") {{
      const me = (getName() || "").trim();
      const isMe = (msg.from === me);
      addChat(msg.from, msg.text, msg.ts, isMe);
      return;
    }}

    if(msg.type === "error") {{
      addSystem("[오류] " + msg.text);
      return;
    }}
  }};

  ws.onerror = () => {{
    addSystem("[연결 오류] 네트워크를 확인해주세요.");
  }};

  ws.onclose = () => {{
    addSystem("[연결 종료] 새로고침하면 다시 연결됩니다.");
    sendBtn.disabled = true;
  }};
</script>
</body>
</html>
"""


@app.get("/")
async def home():
    return HTMLResponse(HTML)


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await hub.connect(ws)

    try:
        while True:
            raw = await ws.receive_text()
            try:
                payload = json.loads(raw)
            except Exception:
                payload = {"type": "unknown"}

            mtype = payload.get("type")

            if mtype == "join":
                room_id = str(payload.get("room_id", ""))[:64]
                username = str(payload.get("username", ""))[:32]
                await hub.join(ws, room_id=room_id, username=username)

            elif mtype == "leave":
                await hub.leave(ws, notify=True)

            elif mtype == "chat":
                text = str(payload.get("text", ""))
                await hub.message(ws, text)

            elif mtype == "rooms_snapshot":
                snapshot = []
                for r in ROOMS:
                    snapshot.append({
                        "room_id": r["id"],
                        "member_count": hub.get_room_members(r["id"]),
                    })
                await hub.send(ws, {"type": "rooms_snapshot", "rooms": snapshot, "ts": time.time()})

            else:
                await hub.send(ws, {"type": "error", "text": "지원하지 않는 요청입니다."})

    except WebSocketDisconnect:
        await hub.disconnect(ws)
    except Exception:
        try:
            await hub.disconnect(ws)
        except Exception:
            pass
        try:
            await ws.close()
        except Exception:
            pass


if __name__ == "__main__":
    import os
    import uvicorn

    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run("main:app", host="0.0.0.0", port=port)
