"""Blob access for docs-service (managed identity, no keys).

Containers (interfaces section 10.2): ``docs`` (originals named by SHA-256), ``layout`` (Document Intelligence JSON named by the SHA-256 of the
source file: the cache of review condition) and ``scenario-packs`` (read only: the register-from-pack intake path). The store is a small protocol so
the pipeline is tested with an in-memory double; :class:`AzureBlobStore` is the real implementation.
"""

from __future__ import annotations

from typing import Any, Protocol


class BlobNotFound(KeyError):
    pass


class BlobStore(Protocol):
    def put(self, container: str, name: str, data: bytes, *, content_type: str, metadata: dict[str, str] | None = None, overwrite: bool = False) -> None: ...
    def get(self, container: str, name: str) -> bytes: ...
    def exists(self, container: str, name: str) -> bool: ...
    def size(self, container: str, name: str) -> int: ...
    def set_metadata(self, container: str, name: str, metadata: dict[str, str]) -> None: ...


class AzureBlobStore:
    """``azure-storage-blob`` with the app's user-assigned identity. The account is reached through its private endpoint (name resolves inside the VNet)."""

    def __init__(self, account_name: str, *, client_id: str | None = None, credential: Any = None, service_client: Any = None) -> None:
        self._account = account_name
        self._client_id = client_id
        self._credential = credential
        self._service = service_client

    def _svc(self) -> Any:
        if self._service is None:
            from azure.storage.blob import BlobServiceClient

            from tfdemo_common.sql import build_credential

            cred = self._credential or build_credential(self._client_id)
            self._service = BlobServiceClient(account_url=f"https://{self._account}.blob.core.windows.net", credential=cred)
        return self._service

    def _blob(self, container: str, name: str) -> Any:
        return self._svc().get_blob_client(container=container, blob=name)

    def put(self, container: str, name: str, data: bytes, *, content_type: str, metadata: dict[str, str] | None = None, overwrite: bool = False) -> None:
        from azure.storage.blob import ContentSettings

        self._blob(container, name).upload_blob(data, overwrite=overwrite, metadata=metadata, content_settings=ContentSettings(content_type=content_type))

    def get(self, container: str, name: str) -> bytes:
        from azure.core.exceptions import ResourceNotFoundError

        try:
            return self._blob(container, name).download_blob().readall()
        except ResourceNotFoundError:
            raise BlobNotFound(f"{container}/{name}") from None

    def exists(self, container: str, name: str) -> bool:
        return bool(self._blob(container, name).exists())

    def size(self, container: str, name: str) -> int:
        from azure.core.exceptions import ResourceNotFoundError

        try:
            return int(self._blob(container, name).get_blob_properties().size)
        except ResourceNotFoundError:
            raise BlobNotFound(f"{container}/{name}") from None

    def set_metadata(self, container: str, name: str, metadata: dict[str, str]) -> None:
        self._blob(container, name).set_blob_metadata(metadata)
