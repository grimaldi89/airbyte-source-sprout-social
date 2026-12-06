# Copyright (c) 2026 Airbyte, Inc., all rights reserved.

from dataclasses import dataclass
from typing import Any, Iterable, Mapping, MutableMapping, Optional

import requests

from airbyte_cdk.sources.declarative.extractors.record_extractor import RecordExtractor
from airbyte_cdk.sources.declarative.transformations import RecordTransformation
from airbyte_cdk.sources.types import Config, StreamSlice, StreamState


@dataclass
class SproutRecordExtractor(RecordExtractor):
    """
    Extracts the records of a Sprout Social API response.

    Responses are documented as ``{"data": [...], "paging": {...}}``, but the docs' example
    for the topics endpoint is a bare JSON array. Both shapes are accepted. A response without
    records (no body, ``{"data": null}``, an error object) yields nothing.
    """

    def extract_records(self, response: requests.Response) -> Iterable[MutableMapping[Any, Any]]:
        try:
            body = response.json()
        except ValueError:
            return
        if isinstance(body, Mapping):
            body = body.get("data")
        if not isinstance(body, list):
            return
        for record in body:
            if isinstance(record, Mapping):
                yield dict(record)


# Listening message fields that the docs' example nests under "listening_metadata", while
# the field table lists them top-level.
LISTENING_METADATA_FIELDS = ("sentiment", "explicit_label", "language")


@dataclass
class FlattenListeningMetadata(RecordTransformation):
    """
    Moves sentiment, explicit_label and language to the top level of a listening message,
    wherever the API puts them, so that the records have one shape.
    """

    def transform(
        self,
        record: MutableMapping[str, Any],
        config: Optional[Config] = None,
        stream_state: Optional[StreamState] = None,
        stream_slice: Optional[StreamSlice] = None,
    ) -> None:
        metadata = record.pop("listening_metadata", None)
        if isinstance(metadata, Mapping):
            for key, value in metadata.items():
                record.setdefault(key, value)
        for key in LISTENING_METADATA_FIELDS:
            record.setdefault(key, None)
