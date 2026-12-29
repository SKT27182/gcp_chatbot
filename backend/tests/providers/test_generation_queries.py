import pytest
from types import SimpleNamespace
from app.core.config import Settings
from app.providers.vector.firestore import FirestoreVectorStore
from app.providers.vector.vertex import VertexVectorStore


@pytest.mark.asyncio
async def test_vertex_sdk_wrapper_returns_ids_for_sidecar_hydration():
    from app.providers.vector.vertex import _AiPlatformIndexClient
    class Message:
        def __init__(self, **kwargs): self.__dict__.update(kwargs)
    Message.Restriction = Message
    Message.Query = Message
    client = object.__new__(_AiPlatformIndexClient)
    client._aiplatform_v1 = SimpleNamespace(IndexDatapoint=Message, FindNeighborsRequest=Message)
    client._endpoint_name = "endpoint"
    client._deployed_id = "deployed"
    def neighbors(*, request):
        assert request.queries[0].datapoint.restricts[0].namespace == "generation"
        return SimpleNamespace(nearest_neighbors=[SimpleNamespace(neighbors=[
            SimpleNamespace(datapoint=SimpleNamespace(datapoint_id="u:d:1:0000"), distance=0.2)])])
    client._match = SimpleNamespace(find_neighbors=neighbors)
    hits = await client.find_neighbors(embedding=[1, 0], top_k=1,
                                      restricts=[{"namespace": "generation", "allow_list": ["1"]}])
    assert hits == [{"datapoint_id": "u:d:1:0000", "distance": 0.2, "metadata": {}}]


@pytest.mark.asyncio
async def test_firestore_filters_generations_before_nearest_and_batches_at_thirty():
    calls = []
    class Query:
        def __init__(self, filters=()): self.filters = filters
        def where(self, field, op, value): return Query((*self.filters, (field, op, value)))
        def find_nearest(self, **kwargs):
            calls.append(self.filters)
            return self
        async def stream(self):
            for value in []: yield value
    store = object.__new__(FirestoreVectorStore)
    store._dimensions = 2
    store._col = lambda uid: Query()
    generations = {f"a{i}": 1 for i in range(35)} | {"b": 2, "c": 2}
    assert await store.query(user_id="u", embedding=[1, 0], top_k=2, document_generations=generations) == []
    assert sorted(len(filters[0][2]) for filters in calls) == [2, 5, 30]
    for filters in calls:
        assert filters[0][:2] == ("document_id", "in")
        assert filters[1][:2] == ("generation", "==")
        assert all(generations[doc] == filters[1][2] for doc in filters[0][2])


@pytest.mark.asyncio
async def test_vertex_restricts_generation_and_rejects_inconsistent_metadata():
    class Client:
        async def find_neighbors(self, **kwargs):
            assert kwargs["restricts"] == [{"namespace": "uid", "allow_list": ["u"]},
                {"namespace": "document_id", "allow_list": ["d"]}, {"namespace": "generation", "allow_list": ["1"]}]
            return [{"datapoint_id": str(i), "metadata": {"document_id": doc, "generation": gen}}
                    for i, (doc, gen) in enumerate([("d", 1), ("d", 2), ("other", 1)])]
    store = VertexVectorStore(Settings(environment="test", embedding_dimensions=2), client=Client())
    hits = await store.query(user_id="u", embedding=[1, 0], top_k=5, document_generations={"d": 1})
    assert len(hits) == 1 and hits[0].generation == 1 and hits[0].document_id == "d"
