"""WebSocket endpoint for real-time meeting state streaming and reconnect synchronization."""

from __future__ import annotations

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.deps import get_container

router = APIRouter(tags=["ws"])


@router.websocket("/ws/meetings/{meeting_id}")
async def ws_meeting(ws: WebSocket, meeting_id: str):
    c = get_container()
    hub = c.session_mgr.ws_hub
    await hub.register(meeting_id, ws)
    try:
        snap = c.repo.get_meeting_snapshot(meeting_id)
        if snap:
            await hub.send_json_safe(ws, {"type": "state_sync", "snapshot": snap})
        active_conn = c.session_mgr.get_active_connection_status(meeting_id)
        if active_conn is not None:
            await hub.send_json_safe(
                ws,
                {
                    "type": "connection_status",
                    "meeting_id": meeting_id,
                    "channels": active_conn,
                    "detail": "",
                },
            )
        while True:
            msg = await ws.receive_text()
            if msg == "ping":
                ok = await hub.send_text_safe(ws, "pong")
                if not ok:
                    break
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        hub.unregister(meeting_id, ws)
