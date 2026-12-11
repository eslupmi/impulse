import json
from collections.abc import Callable

from fastapi import WebSocket

from app.logging import logger
from app.ui.table_config import get_configured_incident_columns


class AsyncIncidentWS:
    """Async WebSocket manager for incident updates"""
    
    def __init__(self):
        self.connections: set[WebSocket] = set()

    async def connect(self, websocket: WebSocket):
        """Accept a new WebSocket connection"""
        await websocket.accept()
        self.connections.add(websocket)
        logger.debug(f"WebSocket connected. Total connections: {len(self.connections)}")

    def disconnect(self, websocket: WebSocket):
        """Remove a WebSocket connection"""
        self.connections.discard(websocket)
        logger.debug(f"WebSocket disconnected. Total connections: {len(self.connections)}")

    async def broadcast(self, event: str, data: dict):
        """Broadcast a message to all connected clients"""
        if not self.connections:
            return

        message = json.dumps({"event": event, "data": data})
        await self._send_to_clients(lambda: message)

    async def _send_to_clients(self, make_message: Callable[[], str]):
        for websocket in tuple(self.connections):
            message = make_message()
            try:
                await websocket.send_text(message)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"Failed to send message to WebSocket: {e}")
                self.connections.discard(websocket)

    async def update_row(self, incident):
        """Send row update to all connected clients"""
        values = self._get_values()
        # An earlier client may block while another update or a row refresh is sent.
        await self._send_to_clients(lambda: json.dumps({"event": "update_row", "data": incident.get_table_data(values)}))

    async def add_row(self, incident):
        """Send new row to all connected clients"""
        row_data = incident.get_table_data(self._get_values())
        await self.broadcast('add_row', row_data)

    async def remove_row(self, incident):
        """Send row removal to all connected clients"""
        row_data = incident.get_table_data(self._get_values())
        await self.broadcast('remove_row', row_data)

    async def send_full_table(self, incidents):
        """Send full table data to all connected clients"""
        data = incidents.get_active_table(self._get_values())
        await self.broadcast('update_data', data)

    async def handle_request_data(self, websocket: WebSocket, incidents, show_full_table: bool = False,
                                  *, uniq_id: str | None = None, refresh_id: int | None = None):
        """Handle request_data event from a specific client"""
        try:
            if isinstance(uniq_id, str) and isinstance(refresh_id, int):
                incident = incidents.get_by_uniq_id(uniq_id)
                if incident is None:
                    event, data = "remove_row", {"uniq_id": uniq_id}
                else:
                    event, data = "update_row", incident.get_table_data(self._get_values())
                message = {"event": event, "data": data, "refresh_id": refresh_id}
            else:
                get_table = incidents.get_full_table if show_full_table else incidents.get_active_table
                message = {"event": "update_data", "data": get_table(self._get_values())}
            await websocket.send_text(json.dumps(message))
        except Exception as e:  # noqa: BLE001
            logger.error(f"Failed to send table data: {e}")

    @staticmethod
    async def handle_ping(websocket: WebSocket):
        """Handle ping event from a specific client"""
        await websocket.send_text(json.dumps({"event": "pong"}))

    ### PRIVATE METHODS ###

    def _get_values(self):
        """Get values mapping for table configuration"""
        values_map = {}
        for field in get_configured_incident_columns():
            values_map[field.name] = field.value
            if field.type == 'link':
                values_map[f'{field.name}Url'] = field.url
        return values_map


# Global instance
incident_ws = AsyncIncidentWS()
