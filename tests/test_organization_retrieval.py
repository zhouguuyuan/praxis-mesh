"""组织 SQLite 真源到可选向量检索的实际消费者；无模型、下载或服务调用。"""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from praxismesh.organization_retrieval import OrganizationRetrieval
from praxismesh.sdk import Platform
from praxismesh.vectors import QdrantMemoryIndex


class TinyEmbedding:
    dimension = 2
    model_id = 'deterministic-test-only'

    def __init__(self):
        self.calls = []
        self.fail = False

    def encode(self, texts):
        self.calls.append(list(texts))
        if self.fail:
            raise RuntimeError('private-path-and-credential-must-not-escape')
        return [[1.0, 0.0] if any(word in text for word in ('滑点', 'friction', 'drag'))
                else [0.0, 1.0] for text in texts]


class LocalClientFixture:
    """实现现有 Qdrant 调用形状；不假装真实 Qdrant 或模型性能验收。"""
    def __init__(self):
        self.points = {}
        self.ignore_filters = False
        self.last_filter = None

    def upsert(self, collection, *, points, wait):
        assert collection == 'shared-existing-collection' and wait is True
        self.points.update({point.id: deepcopy(point) for point in points})

    def query_points(self, collection, *, query, limit, with_payload, query_filter):
        assert collection == 'shared-existing-collection' and with_payload is True
        self.last_filter = query_filter
        points = list(self.points.values())
        if not self.ignore_filters:
            points = [point for point in points if all(point.payload.get(condition.key) == condition.match.value
                                                        for condition in query_filter.must)]
        points.sort(key=lambda point: -sum(a * b for a, b in zip(point.vector, query)))
        return SimpleNamespace(points=points[:limit])


class ExistingIndexFixture:
    _point_id = QdrantMemoryIndex._point_id

    def __init__(self):
        self.embedder = TinyEmbedding()
        self.dimension, self.model_id = self.embedder.dimension, self.embedder.model_id
        self.client = LocalClientFixture()
        self.collection = 'shared-existing-collection'
        self.models = SimpleNamespace(PointStruct=SimpleNamespace, Filter=SimpleNamespace,
                                      FieldCondition=SimpleNamespace, MatchValue=SimpleNamespace)


@pytest.fixture
def world(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    backend = ExistingIndexFixture()
    with Platform(tmp_path / 'state', organization_index=backend) as platform:
        workspace = platform.workspaces.attach(root)
        service = platform.organization
        org = service.create('组织知识实际消费者', workspace_id=workspace.id)
        role = service.create_role(org.id, '执行研究')
        agent = service.register(org.id, workspace.id, 'manual')
        yield platform, service, workspace, org, role, agent, backend


def knowledge(world, scope='role', owner=None, content='成交滑点来自订单簿深度'):
    _, service, _, org, role, _, _ = world
    return service.remember(org.id, scope, owner or role.id, content, 'fixture:observation')


def test_remember_index_semantic_query_and_question_share_current_sqlite_memory(world):
    platform, service, workspace, org, role, agent, backend = world
    bridge = service.memory_retrieval
    assert isinstance(bridge, OrganizationRetrieval)
    memory = knowledge(world)
    indexed = bridge.index(org.id, 'role', role.id, [memory.id])
    assert indexed['indexed'] == 1 and indexed['content_stored_in_vector_payload'] is False
    payload = next(iter(backend.client.points.values())).payload
    assert 'content' not in payload and memory.content not in str(payload)
    assert not platform.store.connection.execute('SELECT 1 FROM contexts WHERE id=?', (memory.id,)).fetchone()
    # 英文查询没有词法命中，确由注入的向量通道消费中文知识。
    assert [item.id for item in service.memories(org.id, 'role', role.id, query='execution friction')] == [memory.id]
    assert bridge.status['status'] == 'available'
    # 在 Router 继续查询公共范围前，验证这次 Role 检索的完整向量过滤器。
    filters = {item.key: item.match.value for item in backend.client.last_filter.must}
    assert filters == {'record_type': 'organization_memory', 'organization_id': org.id,
                       'memory_scope': 'role', 'owner_id': role.id, 'embedding_model': backend.model_id}
    response = platform.organization_router().receive(org.id, 'execution friction', 'semantic-question',
                   received_by=agent.id, intent='question', role_id=role.id, workspace_id=workspace.id)
    assert response['response']['status'] == 'knowledge'
    assert response['response']['knowledge'] == [{'id': memory.id, 'content': memory.content, 'source': memory.source}]
    assert response['response']['instruction_priority'] == 'data_only'


@pytest.mark.parametrize('scope', ['organization', 'workspace', 'role', 'task', 'agent'])
def test_all_five_scopes_have_real_owner_validation_and_vector_consumption(world, scope):
    _, service, workspace, org, role, agent, _ = world
    task = service.create_task(role.id, workspace.id, '记忆作用域任务', ['人工验收'])
    owner = {'organization': org.id, 'workspace': workspace.id, 'role': role.id, 'task': task.id, 'agent': agent.id}[scope]
    memory = knowledge(world, scope, owner)
    service.memory_retrieval.index(org.id, scope, owner, [memory.id])
    assert [item.id for item in service.memories(org.id, scope, owner, query='execution drag')] == [memory.id]


def test_forged_index_metadata_and_ignored_filters_cannot_cross_actual_owners(world):
    _, service, workspace, org, role, _, backend = world
    other_role = service.create_role(org.id, '另一职责')
    other_org = service.create('另一组织', workspace_id=workspace.id)
    foreign_role = service.create_role(other_org.id, '外部职责')
    memory = service.remember(other_org.id, 'role', foreign_role.id, '滑点秘密', 'fixture:private')
    bridge = service.memory_retrieval
    bridge.index(other_org.id, 'role', foreign_role.id, [memory.id])
    backend.client.ignore_filters = True
    point = backend.client.points[backend._point_id(memory.id)]
    point.payload.update(organization_id=org.id, owner_id=role.id)
    assert service.memories(org.id, 'role', role.id, query='friction') == []
    with pytest.raises(ValueError, match='不属于'):
        bridge.index(org.id, 'role', other_role.id, [memory.id])
    with pytest.raises(ValueError):
        bridge(other_org.id, 'role', role.id, 'friction', [])


def test_invalidated_or_superseded_or_migrated_memory_is_never_trusted_from_old_vector(world):
    platform, service, _, org, role, _, _ = world
    bridge = service.memory_retrieval
    old = knowledge(world)
    bridge.index(org.id, 'role', role.id, [old.id])
    current = service.remember(org.id, 'role', role.id, '滑点新结论', 'fixture:new', supersedes=old.id)
    assert service.memories(org.id, 'role', role.id, query='friction') == []
    bridge.index(org.id, 'role', role.id, [current.id])
    target = service.create_role(org.id, '迁移后职责')
    platform.organization_evolution.transfer(role.id, target.id)
    assert service.memories(org.id, 'role', role.id, query='friction') == []
    assert service.memories(org.id, 'role', target.id, query='friction') == []
    # 迁移的 SQLite 真源无需重建即可按字面查阅；语义投影须明确在新归属重新索引。
    assert [item.id for item in service.memories(org.id, 'role', target.id, query='滑点')] == [current.id]
    bridge.index(org.id, 'role', target.id, [current.id])
    assert [item.id for item in service.memories(org.id, 'role', target.id, query='friction')] == [current.id]
    service.invalidate_memory(current.id)
    assert service.memories(org.id, 'role', target.id, query='friction') == []


def test_mandatory_instructions_do_not_depend_on_ranking_or_embedding_health(world):
    _, service, workspace, org, role, agent, backend = world
    for index in range(101):
        service.remember(org.id, 'role', role.id, '必须遵守指令' + str(index), 'human', kind='instruction')
    instruction = service.remember(org.id, 'organization', org.id, '禁止发布', 'human', kind='constraint')
    with pytest.raises(ValueError, match='正式指令'):
        service.memory_retrieval.index(org.id, 'organization', org.id, [instruction.id])
    backend.embedder.fail = True
    lease = service.acquire(agent.id, role.id)
    task = service.create_task(role.id, workspace.id, '有强制纪律的工作', ['人工验收'])
    execution = service.claim(lease.id, lease.token, task.id)
    calls = len(backend.embedder.calls)
    context = service.build_context(execution.id, lease.token)
    assert len(context['instructions']) == 102
    assert any(row['content'] == '禁止发布' for row in context['instructions'])
    assert len(backend.embedder.calls) == calls


def test_explicit_backend_failure_is_visible_and_default_fts_still_works(world):
    platform, service, _, org, role, _, backend = world
    memory = knowledge(world)
    backend.embedder.fail = True
    with pytest.raises(ValueError, match='组织向量检索不可用') as error:
        service.memories(org.id, 'role', role.id, query='滑点')
    assert 'private-path' not in str(error.value)
    assert service.memory_retrieval.status['status'] == 'degraded'
    assert [item.id for item in service.memories(org.id, 'role', role.id)] == [memory.id]
    home = platform.store.home
    # 另一个普通 Platform 没有组织索引，不自动加载模型、创建向量库或依赖旧context_index。
    with Platform(home) as plain:
        assert plain.organization.memory_retrieval is None
        assert [item.id for item in plain.organization.memories(org.id, 'role', role.id, query='滑点')] == [memory.id]


def test_existing_legacy_context_index_does_not_implicitly_enable_organization_rag(tmp_path):
    legacy = SimpleNamespace(for_scope=lambda *args: None)
    with Platform(tmp_path / 'state', context_index=legacy) as platform:
        assert platform.organization.memory_retrieval is None


def test_index_selection_and_metadata_versions_are_checked(world):
    _, service, _, org, role, _, backend = world
    memory = knowledge(world)
    bridge = service.memory_retrieval
    for selected in ([], [memory.id, memory.id], ['missing'], [memory.id] * 101):
        with pytest.raises(ValueError):
            bridge.index(org.id, 'role', role.id, selected)
    bridge.index(org.id, 'role', role.id, [memory.id])
    point = backend.client.points[backend._point_id(memory.id)]
    point.payload['created_at'] -= 1
    assert service.memories(org.id, 'role', role.id, query='friction') == []
    point.payload['created_at'] += 1
    point.payload['embedding_model'] = 'wrong-model'
    assert service.memories(org.id, 'role', role.id, query='friction') == []
