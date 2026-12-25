# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""OpenJiuwen 知识库检索适配器 — 供工作流知识检索节点调用。"""

import logging
from typing import List

from openjiuwen.core.common.logging import workflow_logger

from .base import KBSearchResult, KBServiceAdapter
from .openjiuwen_kb_manager import KBSearchOptions, OpenJiuwenKBManager



logger = logging.getLogger(__name__)

_VALID_INDEX_TYPES = {"vector", "bm25", "hybrid"}

_SEARCH_MODE_MAP = {"doc": "vector", "keyword": "bm25", "mix": "hybrid"}


class OpenJiuwenKBAdapter(KBServiceAdapter):
    """openjiuwen 本地知识库检索适配器。

    直接调用 OpenJiuwenKBManager.search() 进行本地向量检索，
    无需 HTTP 调用外部 RAG 服务。
    """

    @staticmethod
    def _resolve_model_configs(kb: dict, connection_config: dict | None) -> tuple[dict, dict | None]:
        """返回知识库使用的 (model_config, reranker_config)。

        所有 openjiuwen 知识库共用一个连接文件，其中的模型属于最后写入的知识库，
        因此优先取知识库自身的配置；仅旧版知识库文件（无 modelConfig）回退到连接配置。
        两项配置取自同一来源，避免未配置 rerank 的知识库套用其他知识库的 rerank 模型。
        """
        for source in (kb, connection_config or {}):
            model_config = source.get("model_config")
            if model_config and model_config.get("model_service_id"):
                return model_config, source.get("reranker_config")
        raise ValueError("connection_config.model_config with model_service_id is required")

    async def search(
        self,
        query: str,
        *,
        connection_config: dict,
        knowledge_bases: list,
        retrieval_params: dict,
    ) -> List[KBSearchResult]:
        """检索 openjiuwen 本地知识库。"""
        top_k = int(retrieval_params.get("topK", 5))
        search_mode = retrieval_params.get("searchMode", "")
        index_type = _SEARCH_MODE_MAP.get(search_mode, retrieval_params.get("indexType", "vector"))
        if index_type not in _VALID_INDEX_TYPES:
            logger.warning("Unsupported indexType '%s', falling back to 'vector'", index_type)
            index_type = "vector"

        manager = OpenJiuwenKBManager()
        results: List[KBSearchResult] = []

        for kb in knowledge_bases:
            kb_id = kb.get("external_id") or kb.get("knowledge_base_id") or kb.get("id", "")
            if not kb_id:
                workflow_logger.warning("Skipping KB with no id: %s", kb)
                continue

            model_config, reranker_config = self._resolve_model_configs(kb, connection_config)

            raw_results = await manager.search(
                kb_id=str(kb_id),
                query=query,
                options=KBSearchOptions(
                    model_config=model_config,
                    top_k=top_k,
                    index_type=index_type,
                    reranker_config=reranker_config,
                ),
            )

            for item in raw_results:
                score = float(item.get("score", 0.0))
                results.append(
                    KBSearchResult(
                        text=item.get("text", ""),
                        score=score,
                        metadata=item.get("metadata", {}),
                        knowledge_base_id=str(kb_id),
                        knowledge_base_type="INTERNAL",
                    )
                )

        results.sort(key=lambda r: r.score, reverse=True)
        return results[:top_k]
