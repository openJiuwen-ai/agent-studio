# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""OpenJiuwenKBAdapter 单元测试 — 检索模式映射、score 过滤、reranker_config 传递。"""

import json
from unittest.mock import AsyncMock, patch

import pytest

from agent_runtime.common import kb_config_providers
from agent_runtime.common.kb_config_providers import OBSKnowledgeBaseConfigProvider
from agent_runtime.extension.workflow_node.kb_adapter.openjiuwen_adapter import (
    OpenJiuwenKBAdapter,
)
from agent_runtime.extension.workflow_node.kb_adapter.openjiuwen_kb_manager import (
    OpenJiuwenKBManager,
)

pytestmark = pytest.mark.asyncio


def _mock_manager(search_results):
    """创建 mock OpenJiuwenKBManager，search 返回指定结果。"""
    mock = AsyncMock()
    mock.search = AsyncMock(return_value=search_results)
    return mock


_VALID_MODEL_CONFIG = {"model_service_id": "svc-1"}


def _get_opts(mock_cls):
    """从 mock search 调用中提取 KBSearchOptions。"""
    return mock_cls.return_value.search.call_args.kwargs["options"]


async def test_search_mode_doc_maps_to_vector():
    """searchMode=doc 映射到 index_type=vector。"""
    adapter = OpenJiuwenKBAdapter()
    mock_results = [{"text": "hello", "score": 0.9, "metadata": {}}]
    with patch(
        "agent_runtime.extension.workflow_node.kb_adapter.openjiuwen_adapter.OpenJiuwenKBManager",
        return_value=_mock_manager(mock_results),
    ) as mock_cls:
        results = await adapter.search(
            query="q",
            connection_config={"model_config": _VALID_MODEL_CONFIG},
            knowledge_bases=[{"external_id": "kb-1"}],
            retrieval_params={"searchMode": "doc", "topK": 5},
        )
        assert _get_opts(mock_cls).index_type == "vector"
        assert len(results) == 1
        assert results[0].text == "hello"


async def test_search_mode_keyword_maps_to_bm25():
    """searchMode=keyword 映射到 index_type=bm25。"""
    adapter = OpenJiuwenKBAdapter()
    with patch(
        "agent_runtime.extension.workflow_node.kb_adapter.openjiuwen_adapter.OpenJiuwenKBManager",
        return_value=_mock_manager([]),
    ) as mock_cls:
        await adapter.search(
            query="q",
            connection_config={"model_config": _VALID_MODEL_CONFIG},
            knowledge_bases=[{"external_id": "kb-1"}],
            retrieval_params={"searchMode": "keyword"},
        )
        assert _get_opts(mock_cls).index_type == "bm25"


async def test_search_mode_mix_maps_to_hybrid():
    """searchMode=mix 映射到 index_type=hybrid。"""
    adapter = OpenJiuwenKBAdapter()
    with patch(
        "agent_runtime.extension.workflow_node.kb_adapter.openjiuwen_adapter.OpenJiuwenKBManager",
        return_value=_mock_manager([]),
    ) as mock_cls:
        await adapter.search(
            query="q",
            connection_config={"model_config": _VALID_MODEL_CONFIG},
            knowledge_bases=[{"external_id": "kb-1"}],
            retrieval_params={"searchMode": "mix"},
        )
        assert _get_opts(mock_cls).index_type == "hybrid"


async def test_search_fallback_to_index_type():
    """searchMode 未传时，fallback 到 retrieval_params 中的 indexType。"""
    adapter = OpenJiuwenKBAdapter()
    with patch(
        "agent_runtime.extension.workflow_node.kb_adapter.openjiuwen_adapter.OpenJiuwenKBManager",
        return_value=_mock_manager([]),
    ) as mock_cls:
        await adapter.search(
            query="q",
            connection_config={"model_config": _VALID_MODEL_CONFIG},
            knowledge_bases=[{"external_id": "kb-1"}],
            retrieval_params={"indexType": "bm25"},
        )
        assert _get_opts(mock_cls).index_type == "bm25"


async def test_search_fallback_to_vector():
    """searchMode 和 indexType 都未传时，fallback 到 vector。"""
    adapter = OpenJiuwenKBAdapter()
    with patch(
        "agent_runtime.extension.workflow_node.kb_adapter.openjiuwen_adapter.OpenJiuwenKBManager",
        return_value=_mock_manager([]),
    ) as mock_cls:
        await adapter.search(
            query="q",
            connection_config={"model_config": _VALID_MODEL_CONFIG},
            knowledge_bases=[{"external_id": "kb-1"}],
            retrieval_params={},
        )
        assert _get_opts(mock_cls).index_type == "vector"


async def test_search_unsupported_index_type_falls_back_to_vector():
    """不支持的 indexType 回退到 vector。"""
    adapter = OpenJiuwenKBAdapter()
    with patch(
        "agent_runtime.extension.workflow_node.kb_adapter.openjiuwen_adapter.OpenJiuwenKBManager",
        return_value=_mock_manager([]),
    ) as mock_cls:
        await adapter.search(
            query="q",
            connection_config={"model_config": _VALID_MODEL_CONFIG},
            knowledge_bases=[{"external_id": "kb-1"}],
            retrieval_params={"indexType": "unknown"},
        )
        assert _get_opts(mock_cls).index_type == "vector"


async def test_search_raises_when_model_config_missing():
    """缺少 model_config 时抛 ValueError。"""
    adapter = OpenJiuwenKBAdapter()
    with pytest.raises(ValueError, match="model_config"):
        await adapter.search(
            query="q",
            connection_config={},
            knowledge_bases=[{"external_id": "kb-1"}],
            retrieval_params={},
        )


async def test_search_raises_when_model_service_id_missing():
    """model_config 缺少 model_service_id 时抛 ValueError。"""
    adapter = OpenJiuwenKBAdapter()
    with pytest.raises(ValueError, match="model_config"):
        await adapter.search(
            query="q",
            connection_config={"model_config": {}},
            knowledge_bases=[{"external_id": "kb-1"}],
            retrieval_params={},
        )


async def test_search_score_threshold_not_filtered_by_adapter():
    """adapter 不做本地分数过滤，scoreThreshold 过滤由 flow 层统一执行。"""
    adapter = OpenJiuwenKBAdapter()
    mock_results = [
        {"text": "high", "score": 0.9, "metadata": {}},
        {"text": "low", "score": 0.3, "metadata": {}},
    ]
    with patch(
        "agent_runtime.extension.workflow_node.kb_adapter.openjiuwen_adapter.OpenJiuwenKBManager",
        return_value=_mock_manager(mock_results),
    ):
        results = await adapter.search(
            query="q",
            connection_config={"model_config": _VALID_MODEL_CONFIG},
            knowledge_bases=[{"external_id": "kb-1"}],
            retrieval_params={"scoreThreshold": 0.5, "topK": 5},
        )
        assert len(results) == 2


async def test_search_top_k_limits_results():
    """topK 限制返回结果数量。"""
    adapter = OpenJiuwenKBAdapter()
    mock_results = [
        {"text": "doc1", "score": 0.9, "metadata": {}},
        {"text": "doc2", "score": 0.8, "metadata": {}},
        {"text": "doc3", "score": 0.7, "metadata": {}},
    ]
    with patch(
        "agent_runtime.extension.workflow_node.kb_adapter.openjiuwen_adapter.OpenJiuwenKBManager",
        return_value=_mock_manager(mock_results),
    ):
        results = await adapter.search(
            query="q",
            connection_config={"model_config": _VALID_MODEL_CONFIG},
            knowledge_bases=[{"external_id": "kb-1"}],
            retrieval_params={"topK": 2},
        )
        assert len(results) == 2


async def test_search_passes_reranker_config():
    """reranker_config 从 connection_config 传递到 options.reranker_config。"""
    adapter = OpenJiuwenKBAdapter()
    reranker_cfg = {"model_service_id": "rerank-1"}
    with patch(
        "agent_runtime.extension.workflow_node.kb_adapter.openjiuwen_adapter.OpenJiuwenKBManager",
        return_value=_mock_manager([]),
    ) as mock_cls:
        await adapter.search(
            query="q",
            connection_config={
                "model_config": _VALID_MODEL_CONFIG,
                "reranker_config": reranker_cfg,
            },
            knowledge_bases=[{"external_id": "kb-1"}],
            retrieval_params={},
        )
        assert _get_opts(mock_cls).reranker_config == reranker_cfg


async def test_search_skips_kb_without_id():
    """没有 external_id/knowledge_base_id/id 的 KB 被跳过。"""
    adapter = OpenJiuwenKBAdapter()
    with patch(
        "agent_runtime.extension.workflow_node.kb_adapter.openjiuwen_adapter.OpenJiuwenKBManager",
        return_value=_mock_manager([]),
    ) as mock_cls:
        await adapter.search(
            query="q",
            connection_config={"model_config": _VALID_MODEL_CONFIG},
            knowledge_bases=[{"external_id": ""}, {"external_id": "kb-1"}],
            retrieval_params={},
        )
        assert mock_cls.return_value.search.call_count == 1
        assert mock_cls.return_value.search.call_args.kwargs["kb_id"] == "kb-1"


async def test_search_results_sorted_by_score_desc():
    """结果按 score 降序排列。"""
    adapter = OpenJiuwenKBAdapter()
    mock_results = [
        {"text": "low", "score": 0.3, "metadata": {}},
        {"text": "high", "score": 0.9, "metadata": {}},
        {"text": "mid", "score": 0.6, "metadata": {}},
    ]
    with patch(
        "agent_runtime.extension.workflow_node.kb_adapter.openjiuwen_adapter.OpenJiuwenKBManager",
        return_value=_mock_manager(mock_results),
    ):
        results = await adapter.search(
            query="q",
            connection_config={"model_config": _VALID_MODEL_CONFIG},
            knowledge_bases=[{"external_id": "kb-1"}],
            retrieval_params={"topK": 5},
        )
        scores = [r.score for r in results]
        assert scores == sorted(scores, reverse=True)


# ---------------------------------------------------------------------------
# 知识库级模型配置：所有 OpenJiuwen 知识库共用一个连接文件，模型须取自知识库自身
# ---------------------------------------------------------------------------


async def _search_and_collect_options(connection_config, knowledge_bases):
    """执行检索，返回 {kb_id: KBSearchOptions}。"""
    with patch(
        "agent_runtime.extension.workflow_node.kb_adapter.openjiuwen_adapter.OpenJiuwenKBManager",
        return_value=_mock_manager([]),
    ) as mock_cls:
        await OpenJiuwenKBAdapter().search(
            query="q",
            connection_config=connection_config,
            knowledge_bases=knowledge_bases,
            retrieval_params={},
        )
        calls = mock_cls.return_value.search.call_args_list
        return {c.kwargs["kb_id"]: c.kwargs["options"] for c in calls}


async def test_each_kb_uses_its_own_models():
    """两个知识库各自使用自己的 embedding / rerank 模型，不受共享连接影响。"""
    options = await _search_and_collect_options(
        {
            "model_config": {"model_service_id": "model-B"},
            "reranker_config": {"model_service_id": "rerank-B"},
        },
        [
            {
                "external_id": "kb-a",
                "model_config": {"model_service_id": "model-A"},
                "reranker_config": {"model_service_id": "rerank-A"},
            },
            {
                "external_id": "kb-b",
                "model_config": {"model_service_id": "model-B"},
                "reranker_config": {"model_service_id": "rerank-B"},
            },
        ],
    )
    assert options["kb-a"].model_config == {"model_service_id": "model-A"}
    assert options["kb-a"].reranker_config == {"model_service_id": "rerank-A"}
    assert options["kb-b"].model_config == {"model_service_id": "model-B"}
    assert options["kb-b"].reranker_config == {"model_service_id": "rerank-B"}


async def test_kb_without_reranker_does_not_inherit_shared_one():
    """知识库有自己的 embedding 但未配置 rerank 时，不得套用共享连接里别的知识库的 rerank。"""
    options = await _search_and_collect_options(
        {
            "model_config": {"model_service_id": "model-B"},
            "reranker_config": {"model_service_id": "rerank-B"},
        },
        [{"external_id": "kb-a", "model_config": {"model_service_id": "model-A"}}],
    )
    assert not options["kb-a"].reranker_config


async def test_legacy_kb_file_falls_back_to_shared_connection():
    """旧版知识库文件没有 modelConfig（解析为空 dict），回退到共享连接配置。"""
    options = await _search_and_collect_options(
        {
            "model_config": {"model_service_id": "model-B"},
            "reranker_config": {"model_service_id": "rerank-B"},
        },
        [{"external_id": "kb-old", "model_config": {}, "reranker_config": {}}],
    )
    assert options["kb-old"].model_config == {"model_service_id": "model-B"}
    assert options["kb-old"].reranker_config == {"model_service_id": "rerank-B"}


async def test_search_after_restart_does_not_pin_wrong_model_for_upload(monkeypatch):
    """进程重启后先检索再上传：缓存里的知识库必须绑定自己的模型，而不是共享连接的模型。"""
    files = {
        "kb-connection/ir/connection/conn.json": {
            "connectionId": "conn",
            "connectorId": "OpenJiuwen",
            "params": [
                {"code": "model_config", "value": json.dumps({"model_service_id": "model-B"})}
            ],
        },
        "kb-connection/ir/knowledge-base/kb-a.json": {
            "knowledgeBaseId": "kb-a",
            "externalId": "kb-a",
            "connectionId": "conn",
            "modelConfig": {"model_service_id": "model-A"},
        },
    }

    built_models = []

    class _FakeStorage:
        @staticmethod
        async def get_content(object_key):
            return json.dumps(files[object_key])

    class _FakeKB:
        def __init__(self, embed_model, index_type):
            built_models.append(embed_model)
            self.embed_model = embed_model
            self.config = type("Config", (), {"index_type": index_type})()
            self.retriever = None

        @staticmethod
        async def retrieve(query, config):
            return []

    async def _resolve(_self, model_config):
        return model_config["model_service_id"]

    def _embed_model(_self, _kb_id, config):
        return config

    def _build(_self, _kb_id, embed_model, index_type="hybrid"):
        return _FakeKB(embed_model, index_type)

    monkeypatch.setattr(kb_config_providers, "get_storage_provider", _FakeStorage)
    monkeypatch.setattr(kb_config_providers, "_cache", {})
    monkeypatch.setattr(kb_config_providers, "_cache_ts", {})
    monkeypatch.setattr(OpenJiuwenKBManager, "_instance", None)
    monkeypatch.setattr(OpenJiuwenKBManager, "_resolve_embedding_config", _resolve)
    monkeypatch.setattr(OpenJiuwenKBManager, "_get_embed_model", _embed_model)
    monkeypatch.setattr(OpenJiuwenKBManager, "_build_kb", _build)

    kb_config = await OBSKnowledgeBaseConfigProvider().get_kb_config(
        {"configs": {"connectionId": "conn", "knowledgeBaseIds": ["kb-a"]}}
    )
    await OpenJiuwenKBAdapter().search(
        query="q",
        connection_config=kb_config["connection"],
        knowledge_bases=kb_config["knowledge_bases"],
        retrieval_params={},
    )

    # 上传文档时复用的就是这里构建并缓存的知识库实例
    assert built_models == ["model-A"]
