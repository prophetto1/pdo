"""Project-scoped Image dock location, inventory, and content authority."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import hashlib
import hmac
import os
from pathlib import Path
import re
import stat
import threading
from typing import Any, BinaryIO, Iterable, Iterator


IMAGE_FEATURE = "image"
MAX_IMAGE_ITEMS = 10_000
MAX_IMAGE_BYTES = 50 * 1024 * 1024

_MEDIA_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".avif": "image/avif",
    ".svg": "image/svg+xml",
}
_MCP_FORMATS = {
    "image/png": "png",
    "image/jpeg": "jpeg",
    "image/webp": "webp",
    "image/gif": "gif",
    "image/avif": "avif",
    "image/svg+xml": "svg+xml",
}
_NATURAL_PART = re.compile(r"(\d+)")


class ImageDockError(RuntimeError):
    def __init__(self, code: str, message: str, *, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


@dataclass(frozen=True)
class ImageLocation:
    organization_id: str
    project_id: str
    host_key: str
    source: str
    location_kind: str
    availability: str
    display_name: str
    stored_path: str
    root: Path | None
    resettable: bool
    location_id: str | None
    directory_fingerprint: str | None

    @property
    def scope_key(self) -> str:
        return f"{self.organization_id}:{self.project_id}:{self.host_key}:{IMAGE_FEATURE}"

    @property
    def location_key(self) -> str:
        identity = self.directory_fingerprint or self.stored_path
        return hashlib.sha256(f"{self.host_key}\0{identity}".encode("utf-8")).hexdigest()

    @property
    def public_revision(self) -> str:
        return hashlib.sha256(
            f"{self.scope_key}\0{self.location_key}".encode("utf-8")
        ).hexdigest()

    @property
    def host_revision(self) -> str:
        return hashlib.sha256(self.host_key.encode("utf-8")).hexdigest()

    def public(self, *, include_path: bool) -> dict[str, Any]:
        return {
            "feature": IMAGE_FEATURE,
            "source": self.source,
            "location_kind": self.location_kind,
            "availability": self.availability,
            "display_name": self.display_name,
            "display_path": self.stored_path if include_path else None,
            "resettable": self.resettable,
            "location_id": self.location_id,
            "location_revision": self.public_revision,
            "host_revision": self.host_revision,
        }


@dataclass(frozen=True)
class ImageItem:
    image_id: str
    name: str
    media_type: str
    byte_size: int
    modified_at: float
    readable: bool
    path: Path

    def public(self) -> dict[str, Any]:
        return {
            "image_id": self.image_id,
            "name": self.name,
            "media_type": self.media_type,
            "byte_size": self.byte_size,
            "modified_at": self.modified_at,
            "readable": self.readable,
        }


@dataclass(frozen=True)
class ImageContent:
    image_id: str
    name: str
    media_type: str
    mcp_format: str
    byte_size: int
    data: bytes


@dataclass(frozen=True)
class ImageStreamContent:
    image_id: str
    name: str
    media_type: str
    byte_size: int
    handle: BinaryIO

    def chunks(self, chunk_size: int = 256 * 1024) -> Iterator[bytes]:
        try:
            while True:
                chunk = self.handle.read(chunk_size)
                if not chunk:
                    return
                yield chunk
        finally:
            self.close()

    def close(self) -> None:
        if not self.handle.closed:
            self.handle.close()


def directory_fingerprint(host_key: str, directory: str | Path) -> str:
    root = Path(directory).resolve(strict=True)
    if not root.is_dir():
        raise ImageDockError("folder_unavailable", "The selected Image folder is unavailable.", status=409)
    root_stat = root.stat()
    return _directory_fingerprint_from_stat(host_key, root, root_stat)


def _directory_fingerprint_from_stat(host_key: str, root: Path, root_stat: os.stat_result) -> str:
    canonical = os.path.normcase(str(root))
    payload = f"{host_key}\0{canonical}\0{root_stat.st_dev}\0{root_stat.st_ino}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _natural_key(name: str) -> tuple[Any, ...]:
    parts = tuple(
        (0, int(part)) if part.isdigit() else (1, part.casefold())
        for part in _NATURAL_PART.split(name)
    )
    return parts + ((2, name),)


def _media_bytes_match(data: bytes, media_type: str) -> bool:
    head = data[:4096]
    if media_type == "image/png":
        return head.startswith(b"\x89PNG\r\n\x1a\n")
    if media_type == "image/jpeg":
        return head.startswith(b"\xff\xd8\xff")
    if media_type == "image/gif":
        return head.startswith((b"GIF87a", b"GIF89a"))
    if media_type == "image/webp":
        return len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    if media_type == "image/avif":
        return len(head) >= 16 and head[4:8] == b"ftyp" and (
            b"avif" in head[8:32] or b"avis" in head[8:32]
        )
    if media_type == "image/svg+xml":
        normalized = head.lstrip(b"\xef\xbb\xbf\x00\t\r\n ").lower()
        if normalized.startswith(b"<svg"):
            return True
        return normalized.startswith(b"<?xml") and b"<svg" in normalized
    return False


def _media_signature_matches(path: Path, media_type: str) -> bool:
    try:
        with path.open("rb") as handle:
            return _media_bytes_match(handle.read(4096), media_type)
    except OSError:
        return False


def _safe_directory_label(path: str | Path, *, fallback: str) -> str:
    label = Path(path).name.strip()
    return label or fallback


def _path_key(path: str | Path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _final_path_for_fd(file_descriptor: int, requested: Path) -> Path:
    if os.name != "nt":
        raise OSError("opened-file pathname resolution is Windows-only")
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    get_final_path = kernel32.GetFinalPathNameByHandleW
    get_final_path.argtypes = [
        wintypes.HANDLE,
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
    ]
    get_final_path.restype = wintypes.DWORD
    native_handle = msvcrt.get_osfhandle(file_descriptor)
    required = get_final_path(native_handle, None, 0, 0)
    if required == 0:
        raise OSError(ctypes.get_last_error(), "could not resolve opened image handle")
    buffer = ctypes.create_unicode_buffer(required + 1)
    written = get_final_path(native_handle, buffer, len(buffer), 0)
    if written == 0 or written >= len(buffer):
        raise OSError(ctypes.get_last_error(), "could not resolve opened image handle")
    value = buffer.value
    if value.startswith("\\\\?\\UNC\\"):
        value = "\\\\" + value[8:]
    elif value.startswith("\\\\?\\"):
        value = value[4:]
    return Path(value)


def _windows_extended_path(path: Path) -> str:
    value = str(path)
    if value.startswith("\\\\?\\"):
        return value
    if value.startswith("\\\\"):
        return "\\\\?\\UNC\\" + value[2:]
    return "\\\\?\\" + value


def _open_windows_directory(path: Path) -> int:
    import ctypes
    import msvcrt
    from ctypes import wintypes

    create_file = ctypes.WinDLL("kernel32", use_last_error=True).CreateFileW
    create_file.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    create_file.restype = wintypes.HANDLE
    desired_access = 0x0001 | 0x0020 | 0x0080 | 0x00100000
    share_all = 0x00000001 | 0x00000002 | 0x00000004
    open_existing = 3
    backup_semantics = 0x02000000
    open_reparse_point = 0x00200000
    handle = create_file(
        _windows_extended_path(path),
        desired_access,
        share_all,
        None,
        open_existing,
        backup_semantics | open_reparse_point,
        None,
    )
    invalid_handle = ctypes.c_void_p(-1).value
    if handle == invalid_handle:
        raise OSError(ctypes.get_last_error(), "could not pin image directory handle")
    try:
        return msvcrt.open_osfhandle(handle, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    except Exception:
        ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(handle)
        raise


def _open_windows_file_relative(root_descriptor: int, name: str) -> int:
    import ctypes
    import msvcrt
    from ctypes import wintypes

    class UnicodeString(ctypes.Structure):
        _fields_ = [
            ("Length", wintypes.USHORT),
            ("MaximumLength", wintypes.USHORT),
            ("Buffer", wintypes.LPWSTR),
        ]

    class ObjectAttributes(ctypes.Structure):
        _fields_ = [
            ("Length", wintypes.ULONG),
            ("RootDirectory", wintypes.HANDLE),
            ("ObjectName", ctypes.POINTER(UnicodeString)),
            ("Attributes", wintypes.ULONG),
            ("SecurityDescriptor", wintypes.LPVOID),
            ("SecurityQualityOfService", wintypes.LPVOID),
        ]

    class IoStatusBlock(ctypes.Structure):
        _fields_ = [
            ("Status", wintypes.LONG),
            ("Information", ctypes.c_size_t),
        ]

    ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
    nt_create_file = ntdll.NtCreateFile
    nt_create_file.argtypes = [
        ctypes.POINTER(wintypes.HANDLE),
        wintypes.DWORD,
        ctypes.POINTER(ObjectAttributes),
        ctypes.POINTER(IoStatusBlock),
        ctypes.c_void_p,
        wintypes.ULONG,
        wintypes.ULONG,
        wintypes.ULONG,
        wintypes.ULONG,
        ctypes.c_void_p,
        wintypes.ULONG,
    ]
    nt_create_file.restype = wintypes.LONG

    name_buffer = ctypes.create_unicode_buffer(name)
    object_name = UnicodeString(
        Length=len(name.encode("utf-16-le")),
        MaximumLength=ctypes.sizeof(name_buffer),
        Buffer=ctypes.cast(name_buffer, wintypes.LPWSTR),
    )
    attributes = ObjectAttributes(
        Length=ctypes.sizeof(ObjectAttributes),
        RootDirectory=wintypes.HANDLE(msvcrt.get_osfhandle(root_descriptor)),
        ObjectName=ctypes.pointer(object_name),
        Attributes=0x00000040 | 0x00001000,
        SecurityDescriptor=None,
        SecurityQualityOfService=None,
    )
    io_status = IoStatusBlock()
    file_handle = wintypes.HANDLE()
    desired_access = 0x0001 | 0x0080 | 0x00100000
    share_all = 0x00000001 | 0x00000002 | 0x00000004
    file_open = 1
    create_options = 0x00000020 | 0x00000040 | 0x00200000
    status = nt_create_file(
        ctypes.byref(file_handle),
        desired_access,
        ctypes.byref(attributes),
        ctypes.byref(io_status),
        None,
        0,
        share_all,
        file_open,
        create_options,
        None,
        0,
    )
    if status < 0:
        dos_error = ntdll.RtlNtStatusToDosError(status)
        raise OSError(dos_error, "could not open image relative to pinned directory")
    try:
        return msvcrt.open_osfhandle(
            file_handle.value,
            os.O_RDONLY | getattr(os, "O_BINARY", 0),
        )
    except Exception:
        ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(file_handle)
        raise


def _open_validated_image(
    root: Path,
    name: str,
    media_type: str,
    *,
    host_key: str,
    expected_directory_fingerprint: str,
) -> tuple[BinaryIO, int]:
    if not name or Path(name).name != name:
        raise ImageDockError("image_not_found", "The requested image is no longer available.", status=404)
    try:
        canonical_root = root.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ImageDockError(
            "folder_unavailable",
            "The selected Image folder is unavailable on this host.",
            status=409,
        ) from exc
    candidate = canonical_root / name
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    root_descriptor = -1
    descriptor = -1
    try:
        try:
            if os.name == "nt":
                root_descriptor = _open_windows_directory(canonical_root)
                pinned_root_path = _final_path_for_fd(root_descriptor, canonical_root)
            else:
                root_flags = (
                    os.O_RDONLY
                    | getattr(os, "O_CLOEXEC", 0)
                    | getattr(os, "O_DIRECTORY", 0)
                    | getattr(os, "O_NOFOLLOW", 0)
                )
                root_descriptor = os.open(canonical_root, root_flags)
                pinned_root_path = canonical_root
            root_stat = os.fstat(root_descriptor)
            actual_fingerprint = _directory_fingerprint_from_stat(
                host_key,
                canonical_root,
                root_stat,
            )
            if (
                not stat.S_ISDIR(root_stat.st_mode)
                or _path_key(pinned_root_path) != _path_key(canonical_root)
                or not hmac.compare_digest(
                    actual_fingerprint,
                    expected_directory_fingerprint,
                )
            ):
                raise ImageDockError(
                    "folder_unavailable",
                    "The selected Image folder changed on this host.",
                    status=409,
                )
            if os.name == "nt":
                descriptor = _open_windows_file_relative(root_descriptor, name)
            else:
                descriptor = os.open(name, flags, dir_fd=root_descriptor)
        except OSError as exc:
            raise ImageDockError(
                "image_not_found",
                "The requested image is no longer available.",
                status=404,
            ) from exc

        try:
            opened_stat = os.fstat(descriptor)
            opened_outside_root = False
            if os.name == "nt":
                opened_path = _final_path_for_fd(descriptor, candidate)
                opened_outside_root = _path_key(opened_path.parent) != _path_key(canonical_root)
            if (
                opened_outside_root
                or not stat.S_ISREG(opened_stat.st_mode)
                or getattr(opened_stat, "st_nlink", 1) != 1
            ):
                raise ImageDockError(
                    "image_not_found",
                    "The requested image is no longer available.",
                    status=404,
                )
            if opened_stat.st_size > MAX_IMAGE_BYTES:
                raise ImageDockError(
                    "image_too_large",
                    "The requested image exceeds the 50 MiB viewer limit.",
                    status=413,
                )
            head = os.read(descriptor, 4096)
            if not _media_bytes_match(head, media_type):
                raise ImageDockError(
                    "image_type_mismatch",
                    "The requested file no longer matches its supported image type.",
                    status=409,
                )
            os.lseek(descriptor, 0, os.SEEK_SET)
            handle = os.fdopen(descriptor, "rb")
            descriptor = -1
            return handle, opened_stat.st_size
        except OSError as exc:
            raise ImageDockError(
                "image_not_found",
                "The requested image is no longer available.",
                status=404,
            ) from exc
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        if root_descriptor >= 0:
            os.close(root_descriptor)


class ImageDockService:
    def __init__(self, *, location_store, repository_store) -> None:
        self._locations = location_store
        self._repositories = repository_store
        self._inventory_cache: OrderedDict[str, dict[str, ImageItem]] = OrderedDict()
        self._inventory_cache_lock = threading.RLock()

    @property
    def host_key(self) -> str:
        return str(self._repositories.host_key)

    def get_project_location(self, project_context) -> ImageLocation:
        root = self._project_repository_root(
            organization_id=project_context.organization_id,
            project_id=project_context.project_id,
        )
        return self._effective_location(
            organization_id=project_context.organization_id,
            project_id=project_context.project_id,
            project_root=root,
        )

    def select_project_folder(self, project_context, selected_path: str | Path) -> ImageLocation:
        project_root = self._project_repository_root(
            organization_id=project_context.organization_id,
            project_id=project_context.project_id,
        )
        try:
            selected = Path(selected_path).expanduser().resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise ImageDockError(
                "folder_unavailable",
                "The selected Image folder is unavailable.",
                status=409,
            ) from exc
        if not selected.is_dir():
            raise ImageDockError(
                "folder_not_directory",
                "The selected Image location is not a directory.",
                status=400,
            )

        try:
            relative = selected.relative_to(project_root)
        except ValueError:
            kind = "external"
            relative_text = None
            external_root = str(selected)
        else:
            kind = "project_relative"
            relative_text = relative.as_posix() or "."
            external_root = None

        self._locations.upsert_location(
            organization_id=project_context.organization_id,
            project_id=project_context.project_id,
            host_key=self.host_key,
            feature=IMAGE_FEATURE,
            location_kind=kind,
            project_relative_path=relative_text,
            canonical_root=external_root,
            directory_fingerprint=directory_fingerprint(self.host_key, selected),
            selected_by_user_id=project_context.user_id,
        )
        return self._effective_location(
            organization_id=project_context.organization_id,
            project_id=project_context.project_id,
            project_root=project_root,
        )

    def reset_project_location(self, project_context) -> ImageLocation:
        project_root = self._project_repository_root(
            organization_id=project_context.organization_id,
            project_id=project_context.project_id,
        )
        self._locations.delete_location(
            project_context.organization_id,
            project_context.project_id,
            self.host_key,
            IMAGE_FEATURE,
        )
        return self._effective_location(
            organization_id=project_context.organization_id,
            project_id=project_context.project_id,
            project_root=project_root,
        )

    def get_session_location(self, session_scope) -> ImageLocation:
        project_root = self._session_repository_root(session_scope)
        return self._effective_location(
            organization_id=session_scope.organization_id,
            project_id=session_scope.project_id,
            project_root=project_root,
        )

    def list_session_images(self, session_scope) -> tuple[ImageLocation, list[ImageItem]]:
        location = self.get_session_location(session_scope)
        items = self._inventory(location)
        self._remember_inventory(location, items)
        return location, items

    def _resolve_session_item(
        self,
        session_scope,
        image_id: str,
        *,
        expected_location_revision: str | None = None,
    ) -> tuple[ImageLocation, ImageItem]:
        location = self.get_session_location(session_scope)
        if expected_location_revision is not None and not hmac.compare_digest(
            location.public_revision,
            str(expected_location_revision),
        ):
            raise ImageDockError(
                "image_location_changed",
                "The Image location changed. Refresh the inventory and try again.",
                status=409,
            )
        normalized_id = str(image_id or "").strip().lower()
        with self._inventory_cache_lock:
            cached = self._inventory_cache.get(location.location_key)
            item = cached.get(normalized_id) if cached is not None else None
            if cached is not None:
                self._inventory_cache.move_to_end(location.location_key)
        if cached is None:
            items = self._inventory(location)
            self._remember_inventory(location, items)
            item = next((candidate for candidate in items if candidate.image_id == normalized_id), None)
        if item is None:
            raise ImageDockError("image_not_found", "The requested image is no longer available.", status=404)
        if not item.readable:
            raise ImageDockError(
                "image_too_large",
                "The requested image exceeds the 50 MiB viewer limit.",
                status=413,
            )
        if location.root is None:
            raise ImageDockError(
                "folder_unavailable",
                "The selected Image folder is unavailable on this host.",
                status=409,
            )
        return location, item

    def open_session_image(
        self,
        session_scope,
        image_id: str,
        *,
        expected_location_revision: str | None = None,
    ) -> ImageStreamContent:
        """Authorize and open one image for browser streaming from the same handle."""
        location, item = self._resolve_session_item(
            session_scope,
            image_id,
            expected_location_revision=expected_location_revision,
        )
        assert location.root is not None
        if not location.directory_fingerprint:
            raise ImageDockError(
                "folder_unavailable",
                "The selected Image folder is unavailable on this host.",
                status=409,
            )
        handle, byte_size = _open_validated_image(
            location.root,
            item.name,
            item.media_type,
            host_key=location.host_key,
            expected_directory_fingerprint=location.directory_fingerprint,
        )
        return ImageStreamContent(
            image_id=item.image_id,
            name=item.name,
            media_type=item.media_type,
            byte_size=byte_size,
            handle=handle,
        )

    def resolve_session_image(self, session_scope, image_id: str) -> ImageContent:
        """Return bounded bytes for MCP image content after the same scoped open."""
        stream = self.open_session_image(session_scope, image_id)
        try:
            data = stream.handle.read(MAX_IMAGE_BYTES + 1)
        finally:
            stream.close()
        if len(data) > MAX_IMAGE_BYTES:
            raise ImageDockError(
                "image_too_large",
                "The requested image exceeds the 50 MiB viewer limit.",
                status=413,
            )
        return ImageContent(
            image_id=stream.image_id,
            name=stream.name,
            media_type=stream.media_type,
            mcp_format=_MCP_FORMATS[stream.media_type],
            byte_size=len(data),
            data=data,
        )

    def _remember_inventory(self, location: ImageLocation, items: list[ImageItem]) -> None:
        with self._inventory_cache_lock:
            self._inventory_cache[location.location_key] = {
                item.image_id: item for item in items
            }
            self._inventory_cache.move_to_end(location.location_key)
            while len(self._inventory_cache) > 16:
                self._inventory_cache.popitem(last=False)

    def _project_repository_root(self, *, organization_id: str, project_id: str) -> Path:
        roots = self._repositories.list_project_repository_paths(organization_id)
        raw_root = roots.get(str(project_id))
        if not raw_root:
            raise ImageDockError(
                "project_repository_unavailable",
                "The project has no available repository on this host.",
                status=409,
            )
        try:
            root = Path(raw_root).resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise ImageDockError(
                "project_repository_unavailable",
                "The project repository is unavailable on this host.",
                status=409,
            ) from exc
        if not root.is_dir():
            raise ImageDockError(
                "project_repository_unavailable",
                "The project repository is unavailable on this host.",
                status=409,
            )
        return root

    def _session_repository_root(self, session_scope) -> Path:
        try:
            attachment = self._repositories.resolve_attached_repository(
                organization_id=session_scope.organization_id,
                project_id=session_scope.project_id,
                chat_session_id=session_scope.chat_session_id,
            )
        except (LookupError, ValueError) as exc:
            raise ImageDockError(
                "room_or_attachment_not_found",
                "The requested room has no available repository attachment.",
                status=404,
            ) from exc
        expected = (
            str(session_scope.organization_id),
            str(session_scope.project_id),
            str(session_scope.chat_session_id),
        )
        actual = (
            str(attachment.get("organization_id") or ""),
            str(attachment.get("project_id") or ""),
            str(attachment.get("chat_session_id") or ""),
        )
        if actual != expected:
            raise ImageDockError(
                "room_or_attachment_not_found",
                "The requested room has no available repository attachment.",
                status=404,
            )
        return Path(str(attachment["repository_root"])).resolve(strict=True)

    def _effective_location(
        self,
        *,
        organization_id: str,
        project_id: str,
        project_root: Path,
    ) -> ImageLocation:
        row = self._locations.get_location(
            organization_id,
            project_id,
            self.host_key,
            IMAGE_FEATURE,
        )
        if row is None:
            fingerprint = directory_fingerprint(self.host_key, project_root)
            return ImageLocation(
                organization_id=str(organization_id),
                project_id=str(project_id),
                host_key=self.host_key,
                source="project_root",
                location_kind="project_relative",
                availability="available",
                display_name=_safe_directory_label(
                    project_root,
                    fallback="Project repository root",
                ),
                stored_path=str(project_root),
                root=project_root,
                resettable=False,
                location_id=None,
                directory_fingerprint=fingerprint,
            )

        if row["location_kind"] == "project_relative":
            stored_path = str(project_root / str(row["project_relative_path"]))
        else:
            stored_path = str(row["canonical_root"])
        display_name = _safe_directory_label(stored_path, fallback="Selected folder")
        try:
            root = Path(stored_path).resolve(strict=True)
            available = root.is_dir()
            if row["location_kind"] == "project_relative":
                root.relative_to(project_root)
            fingerprint = directory_fingerprint(self.host_key, root)
            available = available and fingerprint == row["directory_fingerprint"]
        except (ImageDockError, OSError, RuntimeError, ValueError):
            root = None
            fingerprint = None
            available = False

        return ImageLocation(
            organization_id=str(organization_id),
            project_id=str(project_id),
            host_key=self.host_key,
            source="override",
            location_kind=str(row["location_kind"]),
            availability="available" if available else "unavailable",
            display_name=display_name,
            stored_path=stored_path,
            root=root if available else None,
            resettable=True,
            location_id=str(row["id"]),
            directory_fingerprint=fingerprint if available else str(row["directory_fingerprint"]),
        )

    def _inventory(self, location: ImageLocation) -> list[ImageItem]:
        if location.availability != "available" or location.root is None:
            raise ImageDockError(
                "folder_unavailable",
                "The selected Image folder is unavailable on this host.",
                status=409,
            )
        root = location.root.resolve(strict=True)
        items: list[ImageItem] = []
        try:
            candidates: Iterable[Path] = root.iterdir()
            for candidate in candidates:
                extension = candidate.suffix.casefold()
                media_type = _MEDIA_TYPES.get(extension)
                if media_type is None:
                    continue
                try:
                    resolved = candidate.resolve(strict=True)
                    if resolved.parent != root or not resolved.is_file():
                        continue
                    stat = resolved.stat()
                except (OSError, RuntimeError):
                    continue
                if not _media_signature_matches(resolved, media_type):
                    continue
                items.append(
                    ImageItem(
                        image_id=hashlib.sha256(candidate.name.encode("utf-8")).hexdigest(),
                        name=candidate.name,
                        media_type=media_type,
                        byte_size=stat.st_size,
                        modified_at=stat.st_mtime,
                        readable=stat.st_size <= MAX_IMAGE_BYTES,
                        path=resolved,
                    )
                )
                if len(items) > MAX_IMAGE_ITEMS:
                    raise ImageDockError(
                        "inventory_too_large",
                        "The selected folder contains more than 10,000 supported images.",
                        status=413,
                    )
        except ImageDockError:
            raise
        except OSError as exc:
            raise ImageDockError(
                "folder_unavailable",
                "The selected Image folder cannot be read.",
                status=409,
            ) from exc
        items.sort(key=lambda item: _natural_key(item.name))
        return items
