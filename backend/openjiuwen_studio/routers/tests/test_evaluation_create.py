#!/usr/bin/env python
# -*- coding: utf-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Regression coverage for the evaluation suite creation response."""
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi import FastAPI, status
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import openjiuwen_studio.core.manager.evaluation as evaluation_manager
import openjiuwen_studio.core.manager.repositories.evaluation_repository as repository_module
from openjiuwen_studio.models.evaluation import EvaluationDB
from openjiuwen_studio.routers.evaluation import evaluation_router, get_current_user


@pytest.fixture
def client(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{(tmp_path / 'evaluation.sqlite3').as_posix()}",
        connect_args={"check_same_thread": False},
    )
    EvaluationDB.__table__.create(engine)
    monkeypatch.setattr(repository_module, "get_db_jw", sessionmaker(bind=engine))

    def override_current_user():
        return {"user_id": "test-user"}

    app = FastAPI()
    app.include_router(evaluation_router, prefix="/evaluation")
    app.dependency_overrides[get_current_user] = override_current_user
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        engine.dispose()


def test_create_returns_id_for_the_persisted_suite(client):
    params = {"suite_name": "Routing evaluation", "space_id": "test-space"}

    created = client.post("/evaluation/create", json=params)
    assert created.status_code == status.HTTP_200_OK
    evaluation_id = created.json()["data"]["evaluation_id"]
    assert str(UUID(evaluation_id)) == evaluation_id

    fetched = client.get(f"/evaluation/{evaluation_id}", params={"space_id": params["space_id"]})
    assert fetched.status_code == status.HTTP_200_OK
    assert fetched.json()["data"]["evaluation_id"] == evaluation_id
    assert fetched.json()["data"]["suite_name"] == params["suite_name"]


def test_duplicate_id_returns_repository_error(client, monkeypatch):
    fixed_id = UUID("c1603c2f-5eb6-4e1d-a068-52d812aea33a")
    monkeypatch.setattr(evaluation_manager, "uuid", SimpleNamespace(uuid4=lambda: fixed_id))
    params = {"suite_name": "Routing evaluation", "space_id": "test-space"}

    assert client.post("/evaluation/create", json=params).status_code == status.HTTP_200_OK
    duplicate = client.post("/evaluation/create", json=params)
    assert duplicate.status_code == status.HTTP_400_BAD_REQUEST
    assert duplicate.json() == {"detail": "This db already exists"}
