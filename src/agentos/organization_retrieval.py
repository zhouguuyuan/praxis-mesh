"""五层组织记忆的可选向量桥；SQLite 是唯一正文与可见性真源。"""
from .context import reciprocal_rank_fusion
from .core.organization import Memory


class OrganizationRetrieval:
    """复用已由可信宿主选择的本地 Qdrant 索引，不选择、下载或加载模型。"""

    def __init__(self, service, context_index=None):
        self.service = service
        self.backend = context_index
        self.status = {'status': 'not_configured' if context_index is None else 'not_queried'}

    def _current(self, org_id, scope, owner_id, identity):
        row = self.service.store.connection.execute('''SELECT * FROM organization_memories
            WHERE id=? AND organization_id=? AND scope=? AND owner_id=? AND valid=1''',
            (identity, org_id, scope, owner_id)).fetchone()
        if row is None:
            raise ValueError('记忆已失效或不属于请求的组织范围')
        return dict(row)

    def index(self, org_id, scope, owner_id, record_ids):
        """明确选择 1–100 条普通知识；索引是可重建投影，不复制正文。"""
        self.service._memory_owner(org_id, scope, owner_id)
        if (not isinstance(record_ids, list) or not 1 <= len(record_ids) <= 100
                or any(not isinstance(item, str) for item in record_ids)
                or len(set(record_ids)) != len(record_ids)):
            raise ValueError('每次索引须选择 1–100 个不同的组织知识 ID')
        if self.backend is None:
            raise ValueError('未配置可选向量索引；现有 SQLite FTS5 仍可使用')
        records = [self._current(org_id, scope, owner_id, identity) for identity in record_ids]
        if any(row['kind'] != 'knowledge' for row in records):
            raise ValueError('向量索引仅用于普通知识；正式指令与约束由执行上下文确定性加载')
        from .vectors import _vectors
        backend = self.backend
        vectors = _vectors(backend.embedder.encode([row['content'] for row in records]), len(records), backend.dimension)
        # embedding 期间可能发生失效或迁移；不把旧归属重新写成有效索引。
        for row in records:
            if self._current(org_id, scope, owner_id, row['id']) != row:
                raise ValueError('索引期间组织知识发生变化，请重新选择当前记忆')
        points = [backend.models.PointStruct(id=backend._point_id(row['id']), vector=vector,
                  payload={'record_type': 'organization_memory', 'record_id': row['id'],
                           'organization_id': org_id, 'memory_scope': scope, 'owner_id': owner_id,
                           'created_at': row['created_at'], 'embedding_model': backend.model_id})
                  for row, vector in zip(records, vectors)]
        backend.client.upsert(backend.collection, points=points, wait=True)
        return {'indexed': len(points), 'model_id': backend.model_id, 'dimension': backend.dimension,
                'mode': 'local', 'content_stored_in_vector_payload': False}

    def _vector_ids(self, org_id, scope, owner_id, query):
        from .vectors import _vectors
        backend, models = self.backend, self.backend.models
        vector = _vectors(backend.embedder.encode([query]), 1, backend.dimension)[0]
        filters = {'record_type': 'organization_memory', 'organization_id': org_id,
                   'memory_scope': scope, 'owner_id': owner_id, 'embedding_model': backend.model_id}
        hits = backend.client.query_points(backend.collection, query=vector, limit=200, with_payload=True,
                   query_filter=models.Filter(must=[models.FieldCondition(key=key, match=models.MatchValue(value=value))
                                                   for key, value in filters.items()])).points
        result = []
        for hit in hits:
            payload = hit.payload or {}
            identity = payload.get('record_id')
            if not isinstance(identity, str) or str(hit.id) != backend._point_id(identity):
                continue
            # 不信任外部索引正确执行过滤；所有 metadata 再与 SQLite 的当前记录核对。
            if any(payload.get(key) != value for key, value in filters.items()):
                continue
            try:
                row = self._current(org_id, scope, owner_id, identity)
            except ValueError:
                continue
            if row['kind'] == 'knowledge' and row['created_at'] == payload.get('created_at'):
                result.append(identity)
        return result

    def __call__(self, org_id, scope, owner_id, query, lexical_ids):
        """融合现有 FTS 候选与向量 ID，返回最多 100 条当前有效记忆。"""
        self.service._memory_owner(org_id, scope, owner_id)
        if not isinstance(query, str) or not query.strip():
            raise ValueError('组织知识查询不能为空')
        if (not isinstance(lexical_ids, list) or len(lexical_ids) > 100
                or any(not isinstance(identity, str) for identity in lexical_ids)):
            raise ValueError('FTS 候选须为不超过 100 项的记忆 ID 列表')
        channels = [lexical_ids]
        self.status = {'status': 'not_configured'}
        if self.backend is not None:
            try:
                if len(query) > 400:
                    raise ValueError('向量查询最长 400 字符，保留 FTS5 结果')
                channels.append(self._vector_ids(org_id, scope, owner_id, query))
                self.status = {'status': 'available', 'mode': 'local', 'model_id': self.backend.model_id}
            except Exception as exc:
                error_type = type(exc).__name__[:80]
                self.status = {'status': 'degraded', 'error_type': error_type, 'fallback': 'sqlite_fts5'}
                raise ValueError('组织向量检索不可用（' + error_type + '）；请检查显式索引，或停用组织向量检索后使用 SQLite FTS5') from None
        output = []
        for identity, _ in reciprocal_rank_fusion(channels):
            try:
                row = self._current(org_id, scope, owner_id, identity)
            except ValueError:
                continue
            output.append(Memory(**row))
            if len(output) == 100:
                break
        return output
