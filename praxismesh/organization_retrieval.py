"""Optional vector bridge for five-layer organization memory; SQLite exclusively owns content and visibility."""
from .context import reciprocal_rank_fusion
from .core.organization import Memory


class OrganizationRetrieval:
    """Reuse a local Qdrant index chosen by the trusted host, without selecting, downloading or loading models."""

    def __init__(self, service, context_index=None):
        self.service = service
        self.backend = context_index
        self.status = {'status': 'not_configured' if context_index is None else 'not_queried'}

    def _current(self, org_id, scope, owner_id, identity):
        row = self.service.store.connection.execute('''SELECT * FROM organization_memories
            WHERE id=? AND organization_id=? AND scope=? AND owner_id=? AND valid=1''',
            (identity, org_id, scope, owner_id)).fetchone()
        if row is None:
            raise ValueError('Memory is stale or outside the requested organization scope')
        return dict(row)

    def index(self, org_id, scope, owner_id, record_ids):
        """Explicitly select1–100 ordinary knowledge items; indexes are rebuildable projections without copied content."""
        self.service._memory_owner(org_id, scope, owner_id)
        if (not isinstance(record_ids, list) or not 1 <= len(record_ids) <= 100
                or any(not isinstance(item, str) for item in record_ids)
                or len(set(record_ids)) != len(record_ids)):
            raise ValueError('Each indexing call requires 1–100 distinct organization knowledge IDs')
        if self.backend is None:
            raise ValueError('Optional vector index is unconfigured; existing SQLite FTS5 remains available')
        records = [self._current(org_id, scope, owner_id, identity) for identity in record_ids]
        if any(row['kind'] != 'knowledge' for row in records):
            raise ValueError('Vector indexes support ordinary knowledge only; execution context deterministically loads formal directives/constraints')
        from .vectors import _vectors
        backend = self.backend
        vectors = _vectors(backend.embedder.encode([row['content'] for row in records]), len(records), backend.dimension)
        # Knowledge can expire/migrate during embedding; never reactivate old ownership through indexing.
        for row in records:
            if self._current(org_id, scope, owner_id, row['id']) != row:
                raise ValueError('Organization knowledge changed during indexing; reselect current memories')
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
            # Do not trust external index filtering; recheck all metadata against current SQLite records.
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
        """Fuse existing FTS candidates and vector IDs, returning at most 100 currently valid memories."""
        self.service._memory_owner(org_id, scope, owner_id)
        if not isinstance(query, str) or not query.strip():
            raise ValueError('Organization knowledge query must not be empty')
        if (not isinstance(lexical_ids, list) or len(lexical_ids) > 100
                or any(not isinstance(identity, str) for identity in lexical_ids)):
            raise ValueError('FTS candidates must be a memory-ID list with at most 100 entries')
        channels = [lexical_ids]
        self.status = {'status': 'not_configured'}
        if self.backend is not None:
            try:
                if len(query) > 400:
                    raise ValueError('Vector queries are limited to 400 characters; FTS5 results retained')
                channels.append(self._vector_ids(org_id, scope, owner_id, query))
                self.status = {'status': 'available', 'mode': 'local', 'model_id': self.backend.model_id}
            except Exception as exc:
                error_type = type(exc).__name__[:80]
                self.status = {'status': 'degraded', 'error_type': error_type, 'fallback': 'sqlite_fts5'}
                raise ValueError('Organization vector retrieval unavailable (' + error_type + '); inspect the explicit index or disable organization vector retrieval and use SQLite FTS5') from None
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
