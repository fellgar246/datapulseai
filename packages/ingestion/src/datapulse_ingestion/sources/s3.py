"""Amazon S3 landing-zone implementation of `Source`."""

import csv
import importlib
import json
from collections.abc import Iterator
from datetime import UTC, datetime
from io import StringIO
from typing import Any, Protocol

from pydantic import BaseModel

from datapulse_core.errors import ConfigurationError, DependencyUnavailableError
from datapulse_core.interfaces import RecordBatch

__all__ = ["S3Client", "S3LandingSource"]


class S3Client(Protocol):
    """Minimal boto3 S3 client surface required by `S3LandingSource`."""

    def list_objects_v2(self, **kwargs: Any) -> dict[str, Any]: ...
    def get_object(self, **kwargs: Any) -> dict[str, Any]: ...


class S3LandingSource:
    """Read incremental JSONL or CSV batches from an S3 landing bucket prefix."""

    def __init__(
        self,
        *,
        name: str,
        bucket: str,
        prefix: str,
        contract_model: type[BaseModel] = BaseModel,
        region: str = "us-east-1",
        client: S3Client | None = None,
    ) -> None:
        self.name = name
        self._bucket = bucket
        self._prefix = prefix.lstrip("/")
        self._contract_model = contract_model
        self._region = region
        self._client = client

    def contract(self) -> type[BaseModel]:
        return self._contract_model

    def _get_client(self) -> S3Client:
        if self._client is not None:
            return self._client
        try:
            boto3 = importlib.import_module("boto3")
        except ImportError as exc:
            raise ConfigurationError("boto3 is required for S3LandingSource") from exc
        self._client = boto3.client("s3", region_name=self._region)
        assert self._client is not None
        return self._client

    def extract(self, since: datetime | None, batch_id: str) -> Iterator[RecordBatch]:
        """Yield one `RecordBatch` containing objects modified after `since`."""
        client = self._get_client()
        try:
            listed = client.list_objects_v2(Bucket=self._bucket, Prefix=self._prefix)
        except Exception as exc:
            raise DependencyUnavailableError(
                f"failed to list S3 prefix s3://{self._bucket}/{self._prefix}: {type(exc).__name__}"
            ) from exc

        contents = sorted(listed.get("Contents", []), key=lambda item: str(item["Key"]))
        records: list[dict[str, Any]] = []

        for item in contents:
            key = str(item["Key"])
            if key.endswith("/"):
                continue
            last_modified = item.get("LastModified")
            if since is not None and isinstance(last_modified, datetime) and last_modified <= since:
                continue
            obj = client.get_object(Bucket=self._bucket, Key=key)
            body = obj["Body"].read()
            text = body.decode("utf-8") if isinstance(body, (bytes, bytearray)) else str(body)
            if key.endswith(".csv"):
                records.extend(dict(row) for row in csv.DictReader(StringIO(text)))
            else:
                for line in text.splitlines():
                    if line.strip():
                        records.append(json.loads(line))

        if records:
            yield RecordBatch(
                source=self.name,
                batch_id=batch_id,
                records=records,
                extracted_at=datetime.now(UTC),
            )
