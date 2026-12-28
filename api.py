import io
import os
import uuid
import wave
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any, Literal

from dotenv import load_dotenv
from fastapi import Cookie, Depends, FastAPI, HTTPException, Query, Response, status
from fastapi.staticfiles import StaticFiles
from livekit import api as livekit_api
from livekit.agents.utils import http_context
from livekit.plugins import sarvam
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from settings_store import integrity_error_types

from call_history_store import (
    get_call,
    get_dashboard_summary,
    initialize_call_history,
    list_calls,
)
from llm_config import get_openrouter_api_key
from manager_store import (
    SESSION_TTL_SECONDS,
    authenticate_manager,
    create_manager,
    create_manager_session,
    delete_manager,
    get_manager_for_session,
    initialize_manager_store,
    list_managers,
    revoke_manager_session,
    update_manager,
)
from order_store import (
    claim_handoff,
    close_handoff,
    create_order,
    delete_order,
    initialize_order_data,
    list_handoffs,
    list_orders,
    normalize_order_id,
    reset_order_data,
    update_order,
)
from settings_store import VOICE_SPEAKERS, initialize_settings, load_settings, save_settings

load_dotenv()

MANAGER_SESSION_COOKIE = "aria_manager_session"


class AriaSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language: str = "auto"
    voice: str = "warm"
    speed: float = Field(default=1.0, ge=0.7, le=1.3)
    tone: str = "empathetic"
    length: str = "short"
    instructions: str = Field(default="", max_length=1500)

    @model_validator(mode="after")
    def validate_choices(self) -> "AriaSettings":
        choices = {
            "language": {"auto", "en", "hi", "hinglish"},
            "voice": {"warm", "bright", "calm", "clear"},
            "tone": {"empathetic", "steady", "professional"},
            "length": {"short", "detailed"},
        }
        for field, allowed in choices.items():
            if getattr(self, field) not in allowed:
                raise ValueError(f"Unsupported {field} setting.")
        return self


class ManagerLogin(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class ManagerCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    password: str = Field(min_length=12, max_length=128)


class ManagerUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str | None = Field(default=None, min_length=3, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    password: str | None = Field(default=None, min_length=12, max_length=128)

    @model_validator(mode="after")
    def require_a_change(self) -> "ManagerUpdate":
        if self.username is None and self.password is None:
            raise ValueError("Provide a username or password to update.")
        return self


class ManagerInfo(BaseModel):
    id: int
    username: str
    created_at: str


class ManagerSessionStatus(BaseModel):
    authenticated: bool
    manager: ManagerInfo | None = None


class OrderFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_name: str = Field(min_length=1, max_length=120)
    phone_last4: str = Field(pattern=r"^\d{4}$")
    item: str = Field(min_length=1, max_length=200)
    value_rupees: int = Field(ge=0, le=1_000_000)
    payment_method: Literal["Prepaid", "Cash on Delivery"]
    status: Literal["Processing", "Shipped", "Out for Delivery", "Delivered", "Cancelled"]
    notes: str = Field(max_length=500)
    delivered_days_ago: int | None = Field(default=None, ge=0, le=36500)

    @field_validator("customer_name", "item", "notes", mode="before")
    @classmethod
    def trim_text_fields(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class OrderCreate(OrderFields):
    order_id: str = Field(pattern=r"^\d{1,32}$")


def require_manager(
    manager_session: str | None = Cookie(default=None, alias=MANAGER_SESSION_COOKIE),
) -> dict[str, int | str]:
    manager = get_manager_for_session(manager_session) if manager_session else None
    if manager is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Manager login required.",
        )
    return manager


@asynccontextmanager
async def lifespan(_: FastAPI):
    production = os.environ.get("ARIA_ENV", "development").lower() == "production"
    if production:
        required = (
            "LIVEKIT_URL",
            "LIVEKIT_API_KEY",
            "LIVEKIT_API_SECRET",
            "SARVAM_API_KEY",
        )
        missing = [name for name in required if not os.environ.get(name)]
        if not get_openrouter_api_key():
            missing.append("OPENROUTER_API_KEY")
        if missing:
            raise RuntimeError(f"Missing required production settings: {', '.join(missing)}")
    initialize_manager_store(
        os.environ.get("ARIA_BOOTSTRAP_MANAGER_USERNAME"),
        os.environ.get("ARIA_BOOTSTRAP_MANAGER_PASSWORD"),
        production=production,
    )
    initialize_settings()
    initialize_order_data()
    initialize_call_history()
    yield


app = FastAPI(title="Aria Voice Service", lifespan=lifespan)


@app.post("/api/auth/login", response_model=ManagerInfo)
def manager_login(credentials: ManagerLogin, response: Response) -> dict[str, int | str]:
    manager = authenticate_manager(credentials.username, credentials.password)
    if manager is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password.",
        )
    token = create_manager_session(int(manager["id"]))
    response.set_cookie(
        MANAGER_SESSION_COOKIE,
        token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        secure=os.environ.get("ARIA_ENV", "development").lower() == "production",
        samesite="strict",
        path="/",
    )
    response.headers["Cache-Control"] = "no-store"
    return manager


@app.post("/api/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
def manager_logout(
    response: Response,
    manager_session: str | None = Cookie(default=None, alias=MANAGER_SESSION_COOKIE),
) -> Response:
    if manager_session:
        revoke_manager_session(manager_session)
    response.delete_cookie(MANAGER_SESSION_COOKIE, path="/", samesite="strict")
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@app.get("/api/auth/status", response_model=ManagerSessionStatus)
def manager_auth_status(
    manager_session: str | None = Cookie(default=None, alias=MANAGER_SESSION_COOKIE),
) -> dict[str, object]:
    manager = get_manager_for_session(manager_session) if manager_session else None
    return {"authenticated": manager is not None, "manager": manager}


@app.get("/api/managers", response_model=list[ManagerInfo])
def get_managers(_: dict[str, int | str] = Depends(require_manager)) -> list[dict[str, int | str]]:
    return list_managers()


@app.post("/api/managers", response_model=ManagerInfo, status_code=status.HTTP_201_CREATED)
def add_manager(
    manager: ManagerCreate,
    _: dict[str, int | str] = Depends(require_manager),
) -> dict[str, int | str]:
    try:
        return create_manager(manager.username, manager.password)
    except integrity_error_types() as error:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A manager with that username already exists.",
        ) from error


@app.put("/api/managers/{manager_id}", response_model=ManagerInfo)
def edit_manager(
    manager_id: int,
    changes: ManagerUpdate,
    current: dict[str, int | str] = Depends(require_manager),
) -> dict[str, int | str]:
    if manager_id == current["id"]:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="You cannot modify your own manager account.",
        )
    try:
        manager = update_manager(
            manager_id,
            username=changes.username,
            password=changes.password,
        )
    except integrity_error_types() as error:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A manager with that username already exists.",
        ) from error
    if manager is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Manager not found.")
    return manager


@app.delete("/api/managers/{manager_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_manager(
    manager_id: int,
    current: dict[str, int | str] = Depends(require_manager),
) -> Response:
    if manager_id == current["id"]:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="You cannot delete your own manager account.",
        )
    result = delete_manager(manager_id)
    if result == "last_manager":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The last manager account cannot be deleted.",
        )
    if result == "not_found":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Manager not found.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.get("/api/settings", response_model=AriaSettings)
def get_settings(_: dict[str, int | str] = Depends(require_manager)) -> AriaSettings:
    return AriaSettings(**load_settings())


@app.put("/api/settings", response_model=AriaSettings)
def put_settings(settings: AriaSettings, _: dict[str, int | str] = Depends(require_manager)) -> AriaSettings:
    save_settings(settings.model_dump())
    return settings


@app.post("/api/settings/preview")
async def preview_settings(
    settings: AriaSettings,
    preview_type: Literal["voice", "speed", "tone"] = Query(alias="type"),
    _: dict[str, int | str] = Depends(require_manager),
) -> Response:
    api_key = os.getenv("SARVAM_API_KEY")
    if not api_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Speech previews are unavailable. Configure SARVAM_API_KEY.",
        )

    language = "hi" if settings.language == "hi" else "hinglish" if settings.language == "hinglish" else "en"
    preview_lines = {
        "en": {
            "sample": "Hello, I'm Aria from Aura Skincare. I'm here to help.",
            "empathetic": "I understand this may be frustrating. I'm here to help you.",
            "steady": "I'm here to help. Let's take this one step at a time.",
            "professional": "I can help with that. Here's what you need to know.",
        },
        "hi": {
            "sample": "नमस्ते, मैं ऑरा स्किनकेयर से आरिया हूँ। मैं आपकी मदद कर सकती हूँ।",
            "empathetic": "मैं समझ सकती हूँ कि यह परेशानी की बात है। मैं आपकी मदद कर सकती हूँ।",
            "steady": "मैं आपकी मदद के लिए यहाँ हूँ। आइए, इसे एक-एक करके देखते हैं।",
            "professional": "मैं इसमें आपकी सहायता कर सकती हूँ। यहाँ ज़रूरी जानकारी है।",
        },
        "hinglish": {
            "sample": "Namaste, main Aura Skincare se Aria hoon. Main aapki help kar sakti hoon.",
            "empathetic": "Main samajh sakti hoon ki yeh frustrating ho sakta hai. Main aapki help ke liye hoon.",
            "steady": "Main yahan aapki help ke liye hoon. Chaliye, ise ek-ek karke dekhte hain.",
            "professional": "Main ismein aapki help kar sakti hoon. Yeh rahi zaroori jaankari.",
        },
    }
    text = (
        preview_lines[language][settings.tone]
        if preview_type == "tone"
        else preview_lines[language]["sample"]
    )
    tts_service = sarvam.TTS(
        target_language_code="hi-IN" if language in {"hi", "hinglish"} else "en-IN",
        model="bulbul:v3",
        speaker=VOICE_SPEAKERS[settings.voice],
        pace=settings.speed,
        min_buffer_size=30,
        api_key=api_key,
    )
    async with http_context.open():
        try:
            audio_frame = await tts_service.synthesize(text).collect()
        finally:
            await tts_service.aclose()

    audio = io.BytesIO()
    with wave.open(audio, "wb") as wav_file:
        wav_file.setnchannels(audio_frame.num_channels)
        wav_file.setsampwidth(2)
        wav_file.setframerate(audio_frame.sample_rate)
        wav_file.writeframes(bytes(audio_frame.data))
    return Response(
        content=audio.getvalue(),
        media_type="audio/wav",
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/session")
def create_session(response: Response) -> dict[str, str]:
    livekit_url = os.environ.get("LIVEKIT_URL")
    api_key = os.environ.get("LIVEKIT_API_KEY")
    api_secret = os.environ.get("LIVEKIT_API_SECRET")
    if not all((livekit_url, api_key, api_secret)):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="LiveKit is not configured. Add the server credentials to .env.",
        )
    if not os.environ.get("SARVAM_API_KEY") or not get_openrouter_api_key():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Aria's voice service is not configured. Please contact support.",
        )

    room_name = f"aria-{uuid.uuid4().hex}"
    identity = f"customer-{uuid.uuid4().hex[:12]}"
    token = (
        livekit_api.AccessToken(api_key, api_secret)
        .with_identity(identity)
        .with_name("Aura Customer")
        .with_ttl(timedelta(minutes=10))
        .with_grants(
            livekit_api.VideoGrants(
                room_join=True,
                room=room_name,
                can_publish=True,
                can_subscribe=True,
                can_publish_data=True,
            )
        )
        .with_room_config(
            livekit_api.RoomConfiguration(
                agents=[livekit_api.RoomAgentDispatch(agent_name="aria")]
            )
        )
        .to_jwt()
    )
    response.headers["Cache-Control"] = "no-store"
    return {"url": livekit_url, "token": token, "room": room_name}


@app.get("/api/orders", response_model=list[OrderCreate])
def get_order_dataset(
    response: Response,
    _: dict[str, int | str] = Depends(require_manager),
) -> list[dict[str, Any]]:
    response.headers["Cache-Control"] = "no-store"
    return list_orders()


@app.post("/api/orders", response_model=OrderCreate, status_code=status.HTTP_201_CREATED)
def add_order(
    order: OrderCreate,
    response: Response,
    _: dict[str, int | str] = Depends(require_manager),
) -> OrderCreate:
    try:
        create_order(order.model_dump())
    except integrity_error_types() as error:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Order {order.order_id} already exists.",
        ) from error
    response.headers["Cache-Control"] = "no-store"
    return order


@app.put("/api/orders/{order_id}", response_model=OrderCreate)
def edit_order(
    order_id: str,
    changes: OrderFields,
    response: Response,
    _: dict[str, int | str] = Depends(require_manager),
) -> OrderCreate:
    normalized_id = normalize_order_id(order_id)
    if not update_order(normalized_id, changes.model_dump()):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found.")
    response.headers["Cache-Control"] = "no-store"
    return OrderCreate(order_id=normalized_id, **changes.model_dump())


@app.delete("/api/orders/{order_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_order(
    order_id: str,
    response: Response,
    _: dict[str, int | str] = Depends(require_manager),
) -> Response:
    if not delete_order(order_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found.")
    response.headers["Cache-Control"] = "no-store"
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@app.post("/api/orders/reset", response_model=list[OrderCreate])
def restore_default_order_dataset(
    response: Response,
    _: dict[str, int | str] = Depends(require_manager),
) -> list[dict[str, Any]]:
    response.headers["Cache-Control"] = "no-store"
    return reset_order_data()


@app.get("/api/calls")
def get_call_history(
    response: Response,
    _: dict[str, int | str] = Depends(require_manager),
) -> list[dict[str, Any]]:
    response.headers["Cache-Control"] = "no-store"
    return list_calls()


@app.get("/api/dashboard/summary")
def get_manager_dashboard_summary(
    response: Response,
    _: dict[str, int | str] = Depends(require_manager),
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    return get_dashboard_summary()


@app.get("/api/calls/{call_id}")
def get_call_history_entry(
    call_id: str,
    response: Response,
    _: dict[str, int | str] = Depends(require_manager),
) -> dict[str, Any]:
    call = get_call(call_id)
    if call is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Call record not found.")
    response.headers["Cache-Control"] = "no-store"
    return call


@app.get("/api/handoffs")
def get_handoffs(_: dict[str, int | str] = Depends(require_manager)) -> list[dict[str, object]]:
    return list_handoffs()


@app.post("/api/handoffs/{handoff_id}/join")
def join_handoff(
    handoff_id: str,
    response: Response,
    _: dict[str, int | str] = Depends(require_manager),
) -> dict[str, str]:
    livekit_url = os.environ.get("LIVEKIT_URL")
    api_key = os.environ.get("LIVEKIT_API_KEY")
    api_secret = os.environ.get("LIVEKIT_API_SECRET")
    if not all((livekit_url, api_key, api_secret)):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="LiveKit is not configured. Add the server credentials to .env.",
        )

    handoff = claim_handoff(handoff_id)
    if handoff is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Support request not found.")
    if handoff["status"] not in {"claimed", "connected"}:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Support request is no longer available.")

    token = (
        livekit_api.AccessToken(api_key, api_secret)
        .with_identity(f"support-{uuid.uuid4().hex[:12]}")
        .with_name("Aura Support")
        .with_ttl(timedelta(hours=1))
        .with_grants(
            livekit_api.VideoGrants(
                room_join=True,
                room=handoff["room_name"],
                can_publish=True,
                can_subscribe=True,
                can_publish_data=False,
            )
        )
        .to_jwt()
    )
    response.headers["Cache-Control"] = "no-store"
    return {"url": livekit_url, "token": token}


@app.post("/api/handoffs/{handoff_id}/close", status_code=status.HTTP_204_NO_CONTENT)
def finish_handoff(
    handoff_id: str,
    _: dict[str, int | str] = Depends(require_manager),
) -> Response:
    if not close_handoff(handoff_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Active support request not found.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


dist_path = Path(__file__).parent / "dist"
if dist_path.is_dir():
    app.mount("/", StaticFiles(directory=dist_path, html=True), name="frontend")
