# llm_scene_v4 G5 Cutover Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make v4 the only workflow for new production runs, persist v4 output through the existing SQLite/Chroma schemas, and prove clean-room operation and v4-only rollback.

**Architecture:** Add a v4-specific `ContentRecord` adapter and writer over the existing memory manager, then atomically create new registry rows as v4 before graph construction. Remove v3-selection commands from the normal CLI, move shared checkpoint plumbing out of the v3 graph module, and use a new-run kill switch plus prior-v4 release rollback instead of switching to v3.

**Tech Stack:** Python 3.12, LangGraph, Pydantic v2, SQLite, ChromaDB adapter, pytest.

**Spec:** `docs/superpowers/specs/2026-09-04-llm-scene-v4-g4-g5-v4-only-design.md`

## Global Constraints

- Owner sequencing update (2026-09-07): proceed with v4 production cutover now,
  without waiting for the comparative G4 baseline campaign. G4 remains an
  optional, separately authorized quality study; it has NOT passed and no
  human-approved G4 report exists. This changes rollout sequencing only, not
  any hard QA, Human Review, Final Guard, persistence or campaign thresholds.
- New production runs use only `llm_scene_v4`; `--campaign` never becomes a `main.py` argument.
- Existing v1/v2/v3 checkpoints are unsupported and are not converted.
- Keep `memory/schema.sql`, Chroma collection `xhs_contents`, embedding text and current vector metadata fields compatible.
- v4 resume never resets revision history or failure budgets.
- Hard QA, verified Human Review and Final Guard remain mandatory.
- A vector write failure compensates the structured row without hiding the original vector exception.
- Shadow/campaign runs never call the production writer.
- Do not delete checkpoint/database/output files. The user will delete old checkpoints after cutover.
- Preserve the user's uncommitted virality scorer changes.
- Run all Python/tests in fresh temporary source snapshots; never use existing
  main/worktree databases or copy `.env` into a test snapshot.

## File Map

- Create `src/nodes/v4/content_writer.py`: validate terminal v4 state, build `ContentRecord`, and persist through the existing memory manager.
- Create `tests/nodes/v4/test_content_writer.py`: exact v4 field mapping, path/hash checks, and compensation behavior.
- Modify `src/graph_v4.py`: wire the v4 writer instead of the v3 node.
- Modify `tests/integration/test_v4_workflow.py` and `tests/integration/v4_harness.py`: exercise the real v4 record boundary.
- Create `tests/integration/test_v4_persistence.py`: temporary SQLite plus fake Chroma end-to-end compatibility.
- Create `src/runtime/checkpointing.py`: neutral checkpoint path/factory shared by graphs and CLI.
- Modify `src/graph.py`, `src/graph_v4.py`, and `main.py`: consume neutral checkpoint plumbing.
- Modify `src/run_registry.py`: v4 default creation and v4-only new-run/resume projections.
- Modify `src/editorial_carousel/workflow_selection.py`: v4 default context while legacy selection remains only until physical retirement.
- Modify `main.py`: remove public v3 selector/shadow-from-v3 commands and create v4 rows before graph selection.
- Modify `tests/test_main.py`, `tests/test_run_registry.py`, and `tests/integration/test_workflow_version_selection.py`: v4-only CLI and registry behavior.
- Update `README.md`, `docs/README.md`, `docs/architecture/workflow.md`, `docs/architecture/editorial-contracts.md`, `docs/architecture/persistence-and-assets.md`, and repository `AGENTS.md` if tracked.

## Test Support Defined by This Plan

- Extend `tests/integration/v4_harness.py` with
  `approved_terminal_state(monkeypatch, tmp_path, *, run_mode="production") -> dict[str, Any]`. It uses the
  existing real v4 contract/workspace/decision builders, stops immediately before the terminal writer, and
  returns a state whose page and decision bytes exist below `tmp_path`.
- `tests/nodes/v4/test_content_writer.py::v4_terminal_state` delegates to that helper.
- `RecordingManager` implements `init_db`, `save_generated_content`, `save_embedding_content`,
  `delete_content_by_id`, `get_content_by_id`, and `get_embedding_content_by_id`; it stores received records
  and can raise configured structured, vector, or cleanup exceptions.
- `RecordingVectorMemory.upsert_content` stores exact `content_id`, `embedding_text`, and `metadata` mappings;
  its `query_similar` test seam returns those stored values without embedding calls.
- Add `V4Harness.run_approved_production_with_writer(writer)` to install a supplied writer function, resume an
  approved production state, and return the terminal state. Task 4 uses this instead of an undefined graph
  fixture.
- `tests/integration/test_v4_clean_room.py::CleanRoomV4Harness` owns temporary checkpoint, registry, memory,
  vector, artifact and publish roots. Its methods are `start_new_beauty_run`, `advance_to_waiting_human`,
  `submit_verified_approval`, `resume`, `publish_attestation`, `structured_content_count`, and
  `vector_content_count`; every dependency is an existing deterministic v4 test double, never a live provider.

---

### Task 1: Build an exact v4-to-ContentRecord adapter

**Files:**
- Create: `src/nodes/v4/content_writer.py`
- Create: `tests/nodes/v4/test_content_writer.py`

**Interfaces:**
- Produces: `build_content_record_v4(state: Mapping[str, Any], *, content_id: str, created_at: str) -> ContentRecord`
- Produces: `verified_rendered_paths_v4(state: Mapping[str, Any]) -> tuple[str, ...]`
- Consumes: `verify_v4_final_policy`, `ContentRecord`, `get_topic_metadata`, v4 terminal contracts and `ArtifactPaths`

- [ ] **Step 1: Write failing exact-mapping tests using a real v4 terminal fixture**

```python
def test_build_content_record_v4_maps_existing_schema_fields(v4_terminal_state):
    record = build_content_record_v4(
        v4_terminal_state,
        content_id="content-v4-001",
        created_at="2026-09-04T12:00:00Z",
    )
    assert record.content_id == "content-v4-001"
    assert record.page_count == len(v4_terminal_state["render_manifest_v4"].pages)
    assert record.card_count == record.page_count
    assert record.template_family == v4_terminal_state["visual_direction_plan"].template_family
    assert record.direction_signature == v4_terminal_state["visual_direction_plan"].canonical_sha256
    assert record.design_signature == v4_terminal_state["carousel_design_plan_v4"].canonical_sha256
    assert record.density_summary == [
        sum(isinstance(element, TextElement) for element in page.scene.elements)
        for page in v4_terminal_state["carousel_design_plan_v4"].pages
    ]
    assert record.color_summary == {
        "palette": list(v4_terminal_state["family_tokens"].palette),
        "page_backgrounds": [page.scene.background for page in v4_terminal_state["carousel_design_plan_v4"].pages],
    }
    assert record.metadata["workflow_version"] == "llm_scene_v4"
```

- [ ] **Step 2: Write failing image-path integrity tests**

```python
def test_build_content_record_v4_rejects_changed_page_bytes(v4_terminal_state):
    page = v4_terminal_state["render_manifest_v4"].pages[0]
    revision_root = v4_terminal_state["artifact_paths"].revision_root
    (revision_root / page.path).write_bytes(b"changed")
    with pytest.raises(Exception, match="sha256"):
        build_content_record_v4(v4_terminal_state, content_id="content-v4-001", created_at="2026-09-04T12:00:00Z")


def test_record_stores_resolvable_verified_page_paths(v4_terminal_state):
    record = build_content_record_v4(v4_terminal_state, content_id="content-v4-001", created_at="2026-09-04T12:00:00Z")
    assert all(Path(path).is_file() for path in record.image_paths)
```

- [ ] **Step 3: Run adapter tests and verify the module is absent**

Run: `pytest -q tests/nodes/v4/test_content_writer.py`

Expected: collection fails because `src.nodes.v4.content_writer` does not exist.

- [ ] **Step 4: Implement terminal validation and exact field mapping**

```python
def build_content_record_v4(state, *, content_id, created_at):
    result = verify_v4_final_policy(state)
    package = require_publish_package(state)
    paths = verified_rendered_paths_v4(state)
    direction = result.inputs.visual_direction_plan
    design = result.inputs.carousel_design_plan
    tokens = require_exact(state, "family_tokens", FamilyTokensV4)
    topic_metadata = get_topic_metadata(require_trends(state), package["topic_id"])
    return ContentRecord(
        content_id=content_id,
        status="reviewed",
        created_at=created_at,
        topic=package["topic"],
        topic_id=package["topic_id"],
        angle=package["angle"],
        angle_id=package["angle_id"],
        domain=topic_metadata["domain"],
        subdomain=topic_metadata["subdomain"],
        title=package["title"],
        content=package["content"],
        hashtags=list(package["hashtags"]),
        image_paths=list(paths),
        card_count=len(paths),
        page_count=len(paths),
        template_family=direction.template_family,
        direction_signature=direction.canonical_sha256,
        design_signature=design.canonical_sha256,
        density_summary=text_counts(design),
        color_summary={"palette": list(tokens.palette), "page_backgrounds": [page.scene.background for page in design.pages]},
        metadata=terminal_metadata_v4(state, result),
    )
```

Populate every existing content/domain/compliance field currently required by `node_p_content_writer`; keep `storyboards=[]`. Verify each page via `read_verified_artifact_snapshot` below the exact revision root before storing its resolved path.

- [ ] **Step 5: Run adapter tests**

Run: `pytest -q tests/nodes/v4/test_content_writer.py`

Expected: exact mapping and byte-tamper tests pass.

- [ ] **Step 6: Commit the v4 adapter**

```bash
git add src/nodes/v4/content_writer.py tests/nodes/v4/test_content_writer.py
git commit -m "feat: adapt v4 output to content memory"
```

---

### Task 2: Persist v4 records with existing compensation semantics

**Files:**
- Modify: `src/nodes/v4/content_writer.py`
- Modify: `tests/nodes/v4/test_content_writer.py`

**Interfaces:**
- Produces: `content_writer_v4_node(state: Mapping[str, Any], *, database_factory: Callable[[], XHSMemoryManager] | None = None) -> dict[str, bool]`
- Consumes: `build_content_record_v4`, `XHSMemoryManager.save_generated_content`, `save_embedding_content`, and `delete_content_by_id`

- [ ] **Step 1: Write failing structured/vector success and compensation tests**

```python
def test_v4_writer_saves_same_record_to_structured_and_vector_memory(v4_terminal_state):
    manager = RecordingManager()
    result = content_writer_v4_node(v4_terminal_state, database_factory=lambda: manager)
    assert result == {"data_writed": True, "current_node": "CONTENT_WRITER"}
    assert manager.structured[0] is manager.vector[0]


def test_v4_writer_compensates_structured_row_when_vector_write_fails(v4_terminal_state):
    manager = RecordingManager(vector_error=RuntimeError("vector boom"))
    with pytest.raises(RuntimeError, match="vector database chromadb") as error:
        content_writer_v4_node(v4_terminal_state, database_factory=lambda: manager)
    assert manager.deleted == [manager.structured[0].content_id]
    assert isinstance(error.value.__cause__, RuntimeError)
    assert str(error.value.__cause__) == "vector boom"
```

- [ ] **Step 2: Run writer tests and verify persistence entry is absent**

Run: `pytest -q tests/nodes/v4/test_content_writer.py -k 'writer'`

Expected: tests fail because `content_writer_v4_node` is not implemented.

- [ ] **Step 3: Implement the writer around the existing manager API**

```python
def content_writer_v4_node(state, *, database_factory=None):
    record = build_content_record_v4(state, content_id=make_content_id(), created_at=utc_now_iso())
    database = database_factory() if database_factory is not None else XHSMemoryManager("data/xhs_memory.db")
    database.init_db("memory/schema.sql")
    database.save_generated_content(record)
    try:
        database.save_embedding_content(record)
    except Exception as vector_error:
        try:
            database.delete_content_by_id(record.content_id)
        except Exception as cleanup_error:
            raise RuntimeError(
                f"Error occurred while saving generated content to vector database chromadb: {vector_error}; compensation delete failed: {cleanup_error}"
            ) from vector_error
        raise RuntimeError(
            f"Error occurred while saving generated content to vector database chromadb: {vector_error}"
        ) from vector_error
    return {"data_writed": True, "current_node": "CONTENT_WRITER"}
```

Keep structured-write errors contextualized as SQLite failures. Verify both structured and vector records exist before returning true.

- [ ] **Step 4: Run all v4 writer tests**

Run: `pytest -q tests/nodes/v4/test_content_writer.py`

Expected: mapping, success, compensation and cleanup-failure tests pass.

- [ ] **Step 5: Commit v4 persistence behavior**

```bash
git add src/nodes/v4/content_writer.py tests/nodes/v4/test_content_writer.py
git commit -m "feat: persist approved v4 content"
```

---

### Task 3: Prove SQLite and Chroma schema compatibility end to end

**Files:**
- Create: `tests/integration/test_v4_persistence.py`
- Modify: `tests/memory/test_memory_manager.py`
- Modify: `tests/memory/test_vector_memory.py`

**Interfaces:**
- Consumes: `content_writer_v4_node`, current `memory/schema.sql`, `XHSMemoryManager`, fake `XHSVectorMemory`
- Produces: executable proof that v4 output fits existing relational and vector schemas without migration

- [ ] **Step 1: Write a failing temporary-SQLite integration test**

```python
def test_v4_terminal_writes_existing_sqlite_and_vector_schemas(v4_terminal_state, tmp_path):
    db_path = tmp_path / "xhs_memory.db"
    vector = RecordingVectorMemory()
    manager = XHSMemoryManager(db_path)
    manager.init_db("memory/schema.sql")
    manager._create_vector_memory = lambda: vector
    result = content_writer_v4_node(v4_terminal_state, database_factory=lambda: manager)
    assert result["data_writed"] is True
    row = manager.list_generated_content(limit=1)[0]
    assert row["page_count"] == len(v4_terminal_state["render_manifest_v4"].pages)
    assert row["direction_signature"] == v4_terminal_state["visual_direction_plan"].canonical_sha256
    assert vector.upserts[0]["metadata"].keys() == EXPECTED_VECTOR_METADATA_KEYS
```

- [ ] **Step 2: Snapshot the current relational columns and vector keys**

```python
EXPECTED_CONTENT_COLUMNS = tuple(
    row[1] for row in sqlite3.connect(db_path).execute("PRAGMA table_info(contents)")
)
assert EXPECTED_CONTENT_COLUMNS == CONTENTS_SCHEMA_COLUMNS
assert set(vector.upserts[0]["metadata"]) == EXPECTED_VECTOR_METADATA_KEYS
```

Define `CONTENTS_SCHEMA_COLUMNS` from the committed `memory/schema.sql` column order and `EXPECTED_VECTOR_METADATA_KEYS` from `_build_vector_metadata`; do not update either expectation by adding v4-only fields.

- [ ] **Step 3: Run the integration test and verify the old v3 writer cannot satisfy v4 metadata assertions**

Run: `pytest -q tests/integration/test_v4_persistence.py`

Expected: test fails until Tasks 1–2 provide the v4 writer and exact mapping.

- [ ] **Step 4: Add retrieval assertions for existing consumers**

Assert `build_memory_context(domain="beauty", subdomain="skincare")` returns the v4 row in `recent_visual_signatures`, and `query_similar` receives unchanged domain/subdomain metadata.

- [ ] **Step 5: Run memory and persistence tests**

Run: `pytest -q tests/integration/test_v4_persistence.py tests/memory/test_memory_manager.py tests/memory/test_vector_memory.py`

Expected: current schema snapshots, v4 row retrieval and vector upsert all pass.

- [ ] **Step 6: Commit compatibility proof**

```bash
git add tests/integration/test_v4_persistence.py tests/memory/test_memory_manager.py tests/memory/test_vector_memory.py
git commit -m "test: prove v4 memory schema compatibility"
```

---

### Task 4: Wire the real v4 writer into the production terminal

**Files:**
- Modify: `src/graph_v4.py`
- Modify: `tests/integration/v4_harness.py`
- Modify: `tests/integration/test_v4_workflow.py`
- Modify: `tests/test_graph_v4.py`

**Interfaces:**
- Consumes: `content_writer_v4_node` from Task 2
- Produces: `final_policy_guard -> content_writer_v4_node -> END` for production; unchanged shadow terminal

- [ ] **Step 1: Write a failing topology/identity test**

```python
def test_v4_graph_uses_v4_content_writer(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(v4content_writer, "content_writer_v4_node", lambda state: calls.append(state) or {"data_writed": True})
    harness = V4Harness(monkeypatch, tmp_path)
    harness.run_approved_production_with_writer(v4content_writer.content_writer_v4_node)
    assert len(calls) == 1
```

Keep a separate test proving the shadow terminal never invokes a database factory that raises immediately.

- [ ] **Step 2: Run the terminal tests and verify graph_v4 still resolves `nodes.content_writer_node`**

Run: `pytest -q tests/integration/test_v4_workflow.py tests/test_graph_v4.py`

Expected: v4-writer identity test fails.

- [ ] **Step 3: Wire the module attribute at graph build time**

```python
from src.nodes.v4 import content_writer as v4content_writer

builder.add_node("content_writer", v4content_writer.content_writer_v4_node)
```

Retain module-level lookup so tests can monkeypatch the v4 node before `create_graph_v4`. Remove the v3-writer comment and sentinel patch from `V4Harness`.

- [ ] **Step 4: Run workflow, writer and persistence tests**

Run: `pytest -q tests/nodes/v4/test_content_writer.py tests/integration/test_v4_workflow.py tests/integration/test_v4_persistence.py tests/test_graph_v4.py`

Expected: production reaches the real v4 boundary; shadow remains isolated.

- [ ] **Step 5: Commit graph wiring**

```bash
git add src/graph_v4.py tests/integration/v4_harness.py tests/integration/test_v4_workflow.py tests/test_graph_v4.py
git commit -m "feat: wire v4 production persistence"
```

---

### Task 5: Move checkpoint plumbing out of the v3 graph module

> G4 execution update: the shared factory, trusted serializer/cache and lifecycle
> helpers were already extracted to `src/visual_runtime/checkpointing.py` in
> commit `4555958`, with fresh-process v4 import-isolation coverage. Reuse that
> module and its existing `_create_checkpointer` interface; do not create a
> second `src/runtime/checkpointing.py`. During G5, verify the remaining CLI
> import wiring and rerun the relevant tests against the cutover changes. The
> original steps below are the historical extraction plan, not a second task
> to implement from scratch.

**Files:**
- Create: `src/runtime/__init__.py`
- Create: `src/runtime/checkpointing.py`
- Modify: `src/graph.py`
- Modify: `src/graph_v4.py`
- Modify: `main.py`
- Create: `tests/runtime/test_checkpointing.py`
- Modify: `tests/test_graph_v4.py`

**Interfaces:**
- Produces: `DEFAULT_CHECKPOINT_PATH: Path`
- Produces: `create_checkpointer(path: str | Path = DEFAULT_CHECKPOINT_PATH) -> SqliteSaver`
- Consumes: existing SQLite checkpointer setup now private to `src.graph`

- [ ] **Step 1: Write a failing import-isolation test**

```python
def test_importing_v4_graph_does_not_import_v3_graph(monkeypatch):
    sys.modules.pop("src.graph", None)
    sys.modules.pop("src.graph_v4", None)
    imported = importlib.import_module("src.graph_v4")
    assert callable(imported.create_graph_v4)
    assert "src.graph" not in sys.modules
```

- [ ] **Step 2: Run the isolation test and verify current reverse import fails**

Run: `pytest -q tests/runtime/test_checkpointing.py tests/test_graph_v4.py -k 'checkpoint or import'`

Expected: `src.graph` appears in `sys.modules` because v4 imports checkpoint symbols from it.

- [ ] **Step 3: Extract neutral checkpoint creation without behavior change**

```python
DEFAULT_CHECKPOINT_PATH = Path("checkpoints.sqlite")


def create_checkpointer(path=DEFAULT_CHECKPOINT_PATH):
    connection = sqlite3.connect(path, check_same_thread=False)
    return SqliteSaver(connection)
```

Move the complete existing setup, connection options and error behavior verbatim; the snippet names the public seam, not a simplified replacement. Update v3 and v4 graphs to import only from `src.runtime.checkpointing`.

- [ ] **Step 4: Run graph/checkpoint tests**

Run: `pytest -q tests/runtime/test_checkpointing.py tests/test_graph_v4.py tests/integration/test_v4_workflow.py tests/integration/test_legacy_editorial_resume.py`

Expected: v4 import is independent; current v3 tests remain green until post-G5 retirement.

- [ ] **Step 5: Commit neutral runtime plumbing**

```bash
git add src/runtime src/graph.py src/graph_v4.py main.py tests/runtime/test_checkpointing.py tests/test_graph_v4.py
git commit -m "refactor: isolate shared checkpoint runtime"
```

---

### Task 6: Make new-run creation atomically v4 and remove v3 selection commands

**Files:**
- Modify: `main.py`
- Modify: `src/run_registry.py`
- Modify: `src/editorial_carousel/workflow_selection.py`
- Modify: `tests/test_main.py`
- Modify: `tests/test_run_registry.py`
- Modify: `tests/integration/test_workflow_version_selection.py`

**Interfaces:**
- Produces: `create_new_v4_run(registry: RunRegistry, *, thread_id: str, focus_keyword: str | None, run_mode: RunMode = "production") -> AgentRun`
- Produces: default `select_workflow_context(registry, thread_id, requested_version=None, run_mode=None) == WorkflowContext("llm_scene_v4", "production")` for missing identities
- Removes: public `--visual-workflow` and `--shadow-v4-from`

- [ ] **Step 1: Write failing parser and atomic-creation tests**

```python
def test_new_and_domain_options_create_v4_production_run(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    registry = RunRegistry(tmp_path / "runs.sqlite")
    run = main.create_new_v4_run(registry, thread_id="new-v4", focus_keyword="防晒")
    assert run.workflow_version == "llm_scene_v4"
    assert run.run_mode == "production"
    assert run.execution_state == "RUNNING"


def test_removed_workflow_selectors_are_rejected():
    with pytest.raises(SystemExit):
        main.parse_cli_args(["--visual-workflow", "llm_scene_v3"])
    with pytest.raises(SystemExit):
        main.parse_cli_args(["--shadow-v4-from", "12"])


def test_missing_run_context_defaults_to_v4(registry):
    assert select_workflow_context(registry, "new-thread") == WorkflowContext("llm_scene_v4", "production")
```

- [ ] **Step 2: Run selection tests and verify current v3 defaults fail**

Run: `pytest -q tests/test_main.py tests/test_run_registry.py tests/integration/test_workflow_version_selection.py -k 'workflow or new or default'`

Expected: current parser/default creation produces v3 or accepts removed selectors.

- [ ] **Step 3: Create the registry identity before selecting/building the graph**

```python
def create_new_v4_run(registry, *, thread_id, focus_keyword, run_mode="production"):
    return registry.create_run(
        thread_id,
        focus_keyword,
        workflow_version="llm_scene_v4",
        run_mode=run_mode,
        execution_state="RUNNING",
    )
```

Use this helper in every new-run branch, including interactive choice `n` and the no-resumable-run path. Then select/build from the persisted row. Do not create a default row first and try to change its immutable version later.

- [ ] **Step 4: Remove selector arguments and v3 checkpoint shadow seeding**

Delete the CLI arguments, `_extract_v3_assembler_copy`, `_seed_v4_shadow_run`, and their tests. Keep campaign source seeding exclusively in the G4 evaluation module. Existing v3 registry parsing may remain internally until post-G5 removal, but normal CLI cannot create or select it.

- [ ] **Step 5: Make resume fail explicitly for unsupported workflow rows**

Before graph construction, reject `run.workflow_version != "llm_scene_v4"` with an actionable error saying old checkpoints are unsupported and must be removed by the user. Do not inspect or mutate the old checkpoint.

- [ ] **Step 6: Run CLI/registry/version tests**

Run: `pytest -q tests/test_main.py tests/test_run_registry.py tests/integration/test_workflow_version_selection.py`

Expected: all new paths are v4; old registry rows fail before graph access; v4 resume remains immutable.

- [ ] **Step 7: Commit v4-only new-run selection**

```bash
git add main.py src/run_registry.py src/editorial_carousel/workflow_selection.py tests/test_main.py tests/test_run_registry.py tests/integration/test_workflow_version_selection.py
git commit -m "feat: make v4 the only new-run workflow"
```

---

### Task 7: Add a v4-only new-run kill switch and rehearse rollback

**Files:**
- Modify: `main.py`
- Modify: `tests/test_main.py`
- Modify: `README.md`
- Modify: `docs/architecture/workflow.md`

**Interfaces:**
- Produces: `new_runs_enabled(environ: Mapping[str, str]) -> bool`
- Consumes: environment variable `XHS_AGENT_DISABLE_NEW_RUNS=1`

- [ ] **Step 1: Write failing kill-switch tests**

```python
def test_disable_new_runs_blocks_creation_without_registry_mutation(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    registry_path = tmp_path / "runs.sqlite"
    monkeypatch.setattr(main, "RUN_REGISTRY_PATH", registry_path)
    monkeypatch.setenv("XHS_AGENT_DISABLE_NEW_RUNS", "1")
    monkeypatch.setattr("sys.argv", ["main.py", "--new"])
    with pytest.raises(SystemExit) as stopped:
        main.main()
    assert stopped.value.code == 1
    registry = RunRegistry(registry_path)
    assert registry.list_recent(20) == []


def test_disable_new_runs_does_not_block_v4_resume(monkeypatch, tmp_path):
    registry = RunRegistry(tmp_path / "runs.sqlite")
    run = registry.create_run("resume-v4", workflow_version="llm_scene_v4", execution_state="INTERRUPTED_RETRYABLE")
    monkeypatch.setenv("XHS_AGENT_DISABLE_NEW_RUNS", "1")
    resumed = main._prepare_run_for_resume(registry, run)
    assert resumed.thread_id == run.thread_id
    assert resumed.execution_state == "RUNNING"
```

- [ ] **Step 2: Run kill-switch tests and verify current CLI ignores the variable**

Run: `pytest -q tests/test_main.py -k 'disable_new_runs'`

Expected: a new registry row is created despite the variable.

- [ ] **Step 3: Implement exact environment parsing before thread/row creation**

```python
def new_runs_enabled(environ):
    value = environ.get("XHS_AGENT_DISABLE_NEW_RUNS", "0")
    if value not in {"0", "1"}:
        raise RunRegistryError("XHS_AGENT_DISABLE_NEW_RUNS must be 0 or 1")
    return value == "0"
```

Check only new-run branches. Listing, review, verification and resume remain available during rollback.

- [ ] **Step 4: Execute the rollback drill against a temporary registry/checkpoint**

Run:

```bash
XHS_AGENT_DISABLE_NEW_RUNS=1 python main.py --new
XHS_AGENT_DISABLE_NEW_RUNS=1 python main.py --runs
```

Use injected temporary paths in the automated integration test; do not point the drill at production state files. Expected: new returns nonzero without a row; list/resume remains functional.

- [ ] **Step 5: Run main and lifecycle tests**

Run: `pytest -q tests/test_main.py tests/test_run_registry.py tests/integration/test_workflow_version_selection.py`

Expected: kill switch and existing v4 lifecycle behavior pass.

- [ ] **Step 6: Commit rollback controls**

```bash
git add main.py tests/test_main.py README.md docs/architecture/workflow.md
git commit -m "feat: add v4 new-run rollback switch"
```

---

### Task 8: Update canonical documentation and run G5 verification

**Files:**
- Modify: `README.md`
- Modify: `docs/README.md`
- Modify: `docs/architecture/workflow.md`
- Modify: `docs/architecture/editorial-contracts.md`
- Modify: `docs/architecture/persistence-and-assets.md`
- Modify: `AGENTS.md` if the repository tracks it
- Create: `tests/integration/test_v4_clean_room.py`

**Interfaces:**
- Consumes: the owner sequencing update above and verified Tasks 1–7; document
  the unexecuted comparative G4 study honestly rather than claiming its approval
- Produces: current v4-only operational documentation and full verification evidence

- [ ] **Step 1: Write a clean-room test with temporary state roots**

```python
def test_clean_room_new_review_resume_export_and_memory(monkeypatch, tmp_path):
    env = isolated_v4_environment(monkeypatch, tmp_path)
    run = env.start_new_beauty_run()
    assert run.workflow_version == "llm_scene_v4"
    env.advance_to_waiting_human(run)
    env.submit_verified_approval(run)
    completed = env.resume(run)
    assert completed.execution_state == "COMPLETED"
    assert env.publish_attestation(run).workflow_version == "llm_scene_v4"
    assert env.structured_content_count() == 1
    assert env.vector_content_count() == 1
```

Use deterministic injected models/assets/renderer; this is an offline orchestration test, not a live Gemini smoke.

- [ ] **Step 2: Run the clean-room test and verify any remaining G5 integration gaps**

Run: `pytest -q tests/integration/test_v4_clean_room.py`

Expected before final integration: failure identifies any unconnected CLI, review, exporter or persistence boundary.

- [ ] **Step 3: Update all canonical current-state documentation**

Document:

- normal `python main.py --new --domain beauty --subdomain skincare --focus_keyword "夏季防晒"` v4 usage;
- removal of `--visual-workflow` and `--shadow-v4-from`;
- campaign-only `--campaign` location;
- v4 producer/consumer/hash contracts;
- existing SQLite/Chroma schema mapping;
- unsupported old checkpoints;
- `XHS_AGENT_DISABLE_NEW_RUNS=1` rollback procedure;
- post-G5 v3 physical-retirement scope.

Do not rewrite historical specs/plans as if v4 had always been the default.

- [ ] **Step 4: Run stale-current-path scans**

Run:

```bash
rg -n 'default.*llm_scene_v3|默认.*v3|--visual-workflow|--shadow-v4-from|reuses the v3 memory writer' README.md docs/README.md docs/architecture src main.py
rg -n 'T[B]D|T[O]DO|NotImplementedError|pass[[:space:]]*$' src tests
```

Expected: removed commands/default claims appear only in historical design/plan records or explicit absence tests; no new placeholder implementation remains.

- [ ] **Step 5: Run focused v4 verification**

Run:

```bash
pytest -q tests/llm_scene_v4 tests/schemas/v4 tests/visual_runtime \
  tests/visual_ai/test_gateway.py tests/visual_ai/test_v4_worker.py \
  tests/visual_design/v4 tests/nodes/v4 tests/review tests/evaluation \
  tests/publishing/test_v4_artifacts.py tests/publishing/test_shadow_artifacts.py \
  tests/integration/test_v4_workflow.py tests/integration/test_v4_persistence.py \
  tests/integration/test_v4_clean_room.py tests/integration/test_v4_three_grammar_render.py \
  tests/integration/test_v4_all_grammars_render.py
```

Expected: all focused tests pass; no live provider calls occur.

- [ ] **Step 6: Run full offline verification**

Run:

```bash
python main.py --help
pytest -q
python -m compileall -q src main.py
git diff --check
```

Expected: help shows the v4-only command surface, all offline tests pass, compilation exits 0, and diff check prints nothing.

- [ ] **Step 7: Run live smokes only after separate approval**

Run only when credentials and project-owner approval are present:

```bash
RUN_LIVE_VISUAL_AI_TESTS=1 pytest -q tests/visual_ai/test_live_gemini.py
RUN_LIVE_ASSET_PROVIDER_TESTS=1 pytest -q tests/asset_resolver/test_live_providers.py
```

- [ ] **Step 8: Commit G5 docs and clean-room evidence**

```bash
git add README.md docs/README.md docs/architecture AGENTS.md tests/integration/test_v4_clean_room.py
git commit -m "docs: complete llm scene v4 G5 cutover"
```

If `AGENTS.md` is supplied externally rather than tracked, omit it from `git add` and report that the external instructions still describe v3.

---

## Post-G5 boundary

After every G5 check passes, create a separate retirement plan for deleting v3 graph/nodes/contracts, legacy checkpoint migration and v3-only tests. Do not combine that destructive deletion with this cutover plan, and do not delete the user's checkpoint or database files from code.
