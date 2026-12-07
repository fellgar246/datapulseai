"""Shared parameters for metadata read routes."""

from typing import Annotated
from uuid import UUID

from fastapi import Depends
from sqlalchemy import ColumnElement

from datapulse_api.pagination import PageParams, page_params
from datapulse_core.db.tables import Dataset

ReadPage = Annotated[PageParams, Depends(page_params)]


def dataset_match(identifier: str) -> ColumnElement[bool]:
    try:
        key = UUID(identifier)
    except ValueError:
        return Dataset.node_id == identifier
    return Dataset.id == key
