"""Google Drive adapters (FR-ING-13, FR-ING-14, D-0056): OAuth client, Drive client and
refresh-token cipher, each behind a Protocol so sync logic is tested with fakes (AC-ING-10).

Google client libraries are synchronous; calls run in a thread.
"""

import asyncio
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, BinaryIO, Protocol

from cryptography.fernet import Fernet, InvalidToken
from google.auth.exceptions import RefreshError
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow  # type: ignore[import-untyped]
from googleapiclient.discovery import build  # type: ignore[import-untyped]
from googleapiclient.errors import HttpError  # type: ignore[import-untyped]
from googleapiclient.http import MediaIoBaseDownload  # type: ignore[import-untyped]

from app.core.config import Settings
from app.modules.ingestion.validation import DOCX, MIME_BY_EXT, PPTX, XLSX

# D-0056: read-only access to the Admin's Drive.
SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]
TOKEN_URI = "https://oauth2.googleapis.com/token"  # noqa: S105  # public endpoint, not a secret
FOLDER_MIME = "application/vnd.google-apps.folder"
# FR-ING-14: Google-native files are exported to Office formats.
GOOGLE_EXPORTS = {
    "application/vnd.google-apps.document": (DOCX, ".docx"),
    "application/vnd.google-apps.spreadsheet": (XLSX, ".xlsx"),
    "application/vnd.google-apps.presentation": (PPTX, ".pptx"),
}
# Drive ids are URL-safe base64-like; anything else never reaches a Drive query string.
_DRIVE_ID = re.compile(r"^[A-Za-z0-9_-]{1,200}$")
_LIST_FIELDS = "nextPageToken, files(id, name, mimeType, size, md5Checksum, modifiedTime)"


class TokenRevokedError(Exception):
    """Google refused the refresh token (revoked or expired grant)."""


class DriveNotFoundError(LookupError):
    pass


class DriveFileTooLargeError(ValueError):
    pass


@dataclass(frozen=True)
class DriveFile:
    id: str
    name: str
    mime_type: str
    size: int | None
    md5: str | None
    modified_time: str

    @property
    def revision(self) -> str:
        # D-0056: md5 for binary files; Google-native files have none, so modifiedTime.
        return self.md5 or self.modified_time

    @property
    def is_folder(self) -> bool:
        return self.mime_type == FOLDER_MIME

    @property
    def export(self) -> tuple[str, str] | None:
        return GOOGLE_EXPORTS.get(self.mime_type)

    @property
    def filename(self) -> str | None:
        """Name to validate and store, or None when the type is not ingested."""
        if self.export is not None:
            return f"{self.name}{self.export[1]}"
        dot = self.name.rfind(".")
        if dot > 0 and self.name[dot:].lower() in MIME_BY_EXT:
            return self.name
        return None


def valid_drive_id(value: str) -> bool:
    return bool(_DRIVE_ID.match(value))


@dataclass(frozen=True)
class OAuthGrant:
    refresh_token: str
    account_email: str


class OAuthClient(Protocol):
    def authorization_url(self, state: str, code_verifier: str) -> str: ...
    async def exchange(self, code: str, code_verifier: str) -> OAuthGrant: ...


class DriveClient(Protocol):
    async def folder(self, folder_id: str) -> DriveFile: ...
    async def file(self, file_id: str) -> DriveFile: ...
    async def children(self, folder_id: str) -> list[DriveFile]: ...
    async def download(self, file: DriveFile, dest: BinaryIO, max_bytes: int) -> None: ...


DriveClientFactory = Callable[[str], DriveClient]


def new_code_verifier() -> str:
    # RFC 7636: 43..128 characters.
    return secrets.token_urlsafe(64)[:128]


class TokenCipher:
    """Fernet encryption of refresh tokens at rest (FR-ING-13)."""

    def __init__(self, key: str) -> None:
        self._fernet = Fernet(key.encode())

    def encrypt(self, token: str) -> bytes:
        return self._fernet.encrypt(token.encode())

    def decrypt(self, data: bytes) -> str:
        try:
            return self._fernet.decrypt(data).decode()
        except InvalidToken:
            # Key rotated or row corrupted: treat like a revoked grant, Admin reconnects.
            raise TokenRevokedError from None

    @classmethod
    def from_settings(cls, settings: Settings) -> "TokenCipher":
        if settings.gdrive_token_key is None:
            raise RuntimeError("GDRIVE_TOKEN_KEY is not set")
        return cls(settings.gdrive_token_key.get_secret_value())


def _secret(settings: Settings) -> str:
    if settings.gdrive_client_secret is None:
        raise RuntimeError("GDRIVE_CLIENT_SECRET is not set")
    return settings.gdrive_client_secret.get_secret_value()


def _client_config(settings: Settings) -> dict[str, Any]:
    return {
        "web": {
            "client_id": settings.gdrive_client_id,
            "client_secret": _secret(settings),
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": TOKEN_URI,
            "redirect_uris": [settings.gdrive_redirect_uri],
        }
    }


class GoogleOAuthClient:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def _flow(self, code_verifier: str) -> Flow:
        return Flow.from_client_config(
            _client_config(self._settings),
            scopes=SCOPES,
            redirect_uri=self._settings.gdrive_redirect_uri,
            code_verifier=code_verifier,
        )

    def authorization_url(self, state: str, code_verifier: str) -> str:
        # offline + consent: Google returns a refresh token on every connect.
        url, _ = self._flow(code_verifier).authorization_url(
            access_type="offline", prompt="consent", state=state
        )
        return str(url)

    async def exchange(self, code: str, code_verifier: str) -> OAuthGrant:
        def run() -> OAuthGrant:
            flow = self._flow(code_verifier)
            flow.fetch_token(code=code)
            creds = flow.credentials
            if not creds.refresh_token:
                raise TokenRevokedError
            about = (
                build("drive", "v3", credentials=creds, cache_discovery=False)
                .about()
                .get(fields="user(emailAddress)")
                .execute()
            )
            return OAuthGrant(creds.refresh_token, str(about["user"]["emailAddress"]))

        return await asyncio.to_thread(run)


def _file(raw: dict[str, Any]) -> DriveFile:
    size = raw.get("size")
    return DriveFile(
        id=str(raw["id"]),
        name=str(raw.get("name", "")),
        mime_type=str(raw.get("mimeType", "")),
        size=int(size) if size is not None else None,
        md5=raw.get("md5Checksum"),
        modified_time=str(raw.get("modifiedTime", "")),
    )


class _CappedWriter:
    def __init__(self, dest: BinaryIO, max_bytes: int) -> None:
        self._dest, self._left = dest, max_bytes

    def write(self, data: bytes) -> int:
        self._left -= len(data)
        if self._left < 0:
            raise DriveFileTooLargeError
        return self._dest.write(data)


class GoogleDriveClient:
    def __init__(self, settings: Settings, refresh_token: str) -> None:
        creds = Credentials(  # type: ignore[no-untyped-call]
            token=None,
            refresh_token=refresh_token,
            token_uri=TOKEN_URI,
            client_id=settings.gdrive_client_id,
            client_secret=_secret(settings),
            scopes=SCOPES,
        )
        self._service = build("drive", "v3", credentials=creds, cache_discovery=False)

    async def _call(self, fn: Callable[[], Any]) -> Any:
        try:
            return await asyncio.to_thread(fn)
        except RefreshError:
            raise TokenRevokedError from None
        except HttpError as exc:
            if exc.resp.status == 404:
                raise DriveNotFoundError from None
            if "exportSizeLimitExceeded" in str(exc.content):
                raise DriveFileTooLargeError from None  # Drive exports stop near 10 MB
            raise

    async def folder(self, folder_id: str) -> DriveFile:
        if not valid_drive_id(folder_id):
            raise DriveNotFoundError
        raw = await self._call(
            lambda: (
                self._service.files()
                .get(
                    fileId=folder_id,
                    fields="id, name, mimeType, modifiedTime",
                    supportsAllDrives=True,
                )
                .execute()
            )
        )
        found = _file(raw)
        if not found.is_folder:
            raise DriveNotFoundError
        return found

    async def file(self, file_id: str) -> DriveFile:
        """Metadata of one file (picked in the Drive browser, D-0060)."""
        if not valid_drive_id(file_id):
            raise DriveNotFoundError
        raw = await self._call(
            lambda: (
                self._service.files()
                .get(
                    fileId=file_id,
                    fields="id, name, mimeType, size, md5Checksum, modifiedTime, trashed",
                    supportsAllDrives=True,
                )
                .execute()
            )
        )
        if raw.get("trashed"):
            raise DriveNotFoundError
        return _file(raw)

    async def children(self, folder_id: str) -> list[DriveFile]:
        if not valid_drive_id(folder_id):
            raise DriveNotFoundError
        files: list[DriveFile] = []
        token: str | None = None
        while True:
            page = await self._call(
                lambda t=token: (  # type: ignore[misc]
                    self._service.files()
                    .list(
                        q=f"'{folder_id}' in parents and trashed = false",
                        fields=_LIST_FIELDS,
                        pageSize=1000,
                        pageToken=t,
                        supportsAllDrives=True,
                        includeItemsFromAllDrives=True,
                    )
                    .execute()
                )
            )
            files += [_file(raw) for raw in page.get("files", [])]
            token = page.get("nextPageToken")
            if not token:
                return files

    async def download(self, file: DriveFile, dest: BinaryIO, max_bytes: int) -> None:
        if file.size is not None and file.size > max_bytes:
            raise DriveFileTooLargeError
        files = self._service.files()
        if file.export is not None:
            request = files.export_media(fileId=file.id, mimeType=file.export[0])
        else:
            request = files.get_media(fileId=file.id, supportsAllDrives=True)

        def run() -> None:
            downloader = MediaIoBaseDownload(_CappedWriter(dest, max_bytes), request)
            done = False
            while not done:
                _, done = downloader.next_chunk()

        await self._call(run)


def google_drive_factory(settings: Settings) -> DriveClientFactory:
    return lambda refresh_token: GoogleDriveClient(settings, refresh_token)
