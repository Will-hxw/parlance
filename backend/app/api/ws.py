"""WebSocket endpoint for real-time meeting state streaming and reconnect synchronization."""

from __future__ import annotations

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.deps import get_container

router = APIRouter(tags=["ws"])


@router.websocket("/ws/meetings/{meeting_id}")
async def ws_meeting(ws: WebSocket, meeting_id: str):
    c = get_container()
    await c.session_mgr.ws_hub.register(meeting_id, ws)
    try:
        snap = c.repo.get_meeting_snapshot(meeting_id)
        if snap:
            await ws.send_json({"type": "state_sync", "snapshot": snap})
        while True:
            msg = await ws.receive_text()
            if msg == "ping":
                await ws.send_text("pong")
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        c.session_mgr.ws_hub.unregister(meeting_id, ws)
