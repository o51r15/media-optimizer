"""Routes for the user's own servers (Radarr, Sonarr, Plex, Jellyfin) and for the messages they send."""

from __future__ import annotations

import base64
import binascii
import os
from collections.abc import Callable
from typing import Literal

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field, SecretStr

from .. import pathmap, secrets
from ..integrations import Integrations
from ..providers import arr
from ..providers.http import ServiceError

ArrName = Literal["radarr", "sonarr"]
ServerName = Literal["radarr", "sonarr", "plex", "jellyfin"]


class ServerIn(BaseModel):
    url: str = Field(min_length=1, max_length=500)
    key: SecretStr | None = Field(None, max_length=500)


class FolderIn(BaseModel):
    remote: str = Field(min_length=1, max_length=1000)
    local: str = Field(min_length=1, max_length=1000)
    add_library: bool = False


def build_router(hub: Integrations, create_library: Callable[[str, str, str], dict]) -> APIRouter:
    r = APIRouter()

    def run(action):
        try:
            return action()
        except (ServiceError, secrets.SecretStoreError) as e:
            raise HTTPException(400, str(e)) from None

    @r.get("/api/integrations/{app}")
    def status(app: ServerName):
        return hub.status(app)

    @r.put("/api/integrations/{app}")
    def save(app: ServerName, body: ServerIn):
        """Save the address and key. Does not contact the server."""
        run(lambda: hub.save(app, body.url, body.key.get_secret_value().strip() if body.key else None))
        return hub.status(app)

    @r.delete("/api/integrations/{app}")
    def remove(app: ServerName):
        run(lambda: hub.remove(app))
        return hub.status(app)

    @r.post("/api/integrations/{app}/test")
    def test(app: ServerName):
        run(lambda: hub.test(app))
        return hub.status(app)

    @r.get("/api/integrations/{app}/folders")
    def folders(app: ServerName):
        return run(lambda: hub.folders(app))

    @r.post("/api/integrations/{app}/folders")
    def match_folder(app: ServerName, body: FolderIn):
        """Say where a server folder is on this computer, and optionally add it as a library."""
        if not pathmap.is_absolute(body.remote):
            raise HTTPException(400, "the server folder must be a full path")
        local = os.path.normpath(body.local.strip())
        if not os.path.isabs(local) or not os.path.isdir(local):
            raise HTTPException(400, f"folder not found on this computer: {local}")
        library = None
        if body.add_library:
            if app not in arr.APPS:
                raise HTTPException(400, "libraries can only be added from Radarr or Sonarr")
            name = pathmap.last_name(body.remote) or arr.APPS[app].name
            library = create_library(name, arr.APPS[app].kind, local)
        run(lambda: hub.set_mapping(app, body.remote, local))
        return {"ok": True, "library": library}

    @r.post("/api/integrations/{app}/names")
    def names(app: ArrName):
        return {"changed": run(lambda: hub.sync_names(app))}

    @r.post("/api/integrations/{app}/webhook-password")
    def webhook_password(app: ArrName):
        """Make a new password for incoming messages. It is shown this once; the old one stops working."""
        return {"password": run(lambda: hub.new_webhook_password(app))}

    @r.post("/api/webhooks/{app}")
    @r.put("/api/webhooks/{app}")
    def webhook(app: ArrName, body: dict, authorization: str = Header("")):
        scheme, _, value = authorization.partition(" ")
        try:
            password = base64.b64decode(value, validate=True).decode().partition(":")[2]
        except (binascii.Error, UnicodeDecodeError):
            password = ""
        if scheme.lower() != "basic" or not run(lambda: hub.webhook_allowed(app, password)):
            raise HTTPException(401, "wrong or missing password")
        return hub.webhook(app, body)

    return r
