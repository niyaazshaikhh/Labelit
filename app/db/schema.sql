-- Labelit — SQLite Schema v1
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS app_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Editable element_type vocabulary shared by CDR objects and screenshot annotations
CREATE TABLE IF NOT EXISTS element_types (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    sort_order INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

-- Editable label panel field definitions (builtin + user custom fields)
CREATE TABLE IF NOT EXISTS label_field_defs (
    field_key TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    field_type TEXT NOT NULL CHECK (
        field_type IN ('short_text', 'long_text', 'dropdown', 'multi_select', 'checkbox', 'number', 'date', 'tags')
    ),
    options_json TEXT NOT NULL DEFAULT '[]',
    sort_order INTEGER NOT NULL DEFAULT 0,
    visible INTEGER NOT NULL DEFAULT 1,
    is_builtin INTEGER NOT NULL DEFAULT 0,
    is_advanced INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

-- Editable dropdown/choice lists (statuses, element_types, link_types, job_steps)
CREATE TABLE IF NOT EXISTS label_lists (
    list_kind TEXT NOT NULL CHECK (list_kind IN ('status', 'element_type', 'link_type', 'job_step')),
    item_key TEXT NOT NULL,
    label TEXT NOT NULL,
    color TEXT NOT NULL DEFAULT '',
    sort_order INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (list_kind, item_key)
);

-- Tracked files. Paths inside library_root are stored POSIX-relative so labels
-- survive drive-letter changes or moving to another PC.
CREATE TABLE IF NOT EXISTS files (
    id TEXT PRIMARY KEY,
    path_kind TEXT NOT NULL CHECK (path_kind IN ('library_relative', 'external_absolute')),
    rel_path TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    ext TEXT NOT NULL DEFAULT '',
    size_bytes INTEGER NOT NULL DEFAULT 0,
    mtime_ns INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT,
    cdr_format TEXT, -- zip_cdr | riff_cdr | unknown_cdr | NULL
    status TEXT NOT NULL DEFAULT 'unlabeled' CHECK (status IN ('unlabeled', 'in_progress', 'done')),
    missing INTEGER NOT NULL DEFAULT 0,
    last_seen_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_files_status ON files(status);
CREATE INDEX IF NOT EXISTS idx_files_updated_at ON files(updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_files_status_updated ON files(status, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_files_sha256 ON files(sha256);
CREATE INDEX IF NOT EXISTS idx_files_size ON files(size_bytes);
CREATE INDEX IF NOT EXISTS idx_files_ext ON files(ext);

CREATE TABLE IF NOT EXISTS file_labels (
    file_id TEXT PRIMARY KEY REFERENCES files(id) ON DELETE CASCADE,
    client_brand TEXT NOT NULL DEFAULT '',
    product TEXT NOT NULL DEFAULT '',
    design_type TEXT NOT NULL DEFAULT '',
    production_type TEXT NOT NULL DEFAULT '',
    approval_status TEXT NOT NULL DEFAULT '',
    style_tags_raw TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    custom_fields_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);

-- Phase 2: normalized tags, named groups, and typed links
CREATE TABLE IF NOT EXISTS tags (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS file_tags (
    file_id TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    PRIMARY KEY (file_id, tag_id)
);

CREATE INDEX IF NOT EXISTS idx_file_tags_tag ON file_tags(tag_id);

CREATE TABLE IF NOT EXISTS groups (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    description TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'group' CHECK (kind IN ('group', 'job')),
    client_brand TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'in_progress' CHECK (status IN ('unlabeled', 'in_progress', 'done')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS group_items (
    group_id TEXT NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    entity_type TEXT NOT NULL CHECK (entity_type IN ('file', 'page', 'object', 'screenshot')),
    entity_id TEXT NOT NULL,
    step_role TEXT NOT NULL DEFAULT '',
    sort_order INTEGER NOT NULL DEFAULT 0,
    added_at TEXT NOT NULL,
    PRIMARY KEY (group_id, entity_type, entity_id)
);

CREATE INDEX IF NOT EXISTS idx_group_items_entity ON group_items(entity_type, entity_id);

-- Phase 2: persistent @-mentions extracted from notes (survive rename/move via UUID)
CREATE TABLE IF NOT EXISTS note_mentions (
    source_file_id TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    target_file_id TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    PRIMARY KEY (source_file_id, target_file_id)
);

CREATE INDEX IF NOT EXISTS idx_note_mentions_target ON note_mentions(target_file_id);

-- Verified export bundles and the items inside them (drives Done status lifecycle)
CREATE TABLE IF NOT EXISTS exports (
    id TEXT PRIMARY KEY,
    bundle_dir TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'references',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS export_items (
    export_id TEXT NOT NULL REFERENCES exports(id) ON DELETE CASCADE,
    item_type TEXT NOT NULL CHECK (item_type IN ('file', 'screenshot')),
    item_id TEXT NOT NULL,
    PRIMARY KEY (export_id, item_type, item_id)
);

CREATE INDEX IF NOT EXISTS idx_export_items_lookup ON export_items(item_type, item_id);

-- Persistent Workspaces (saved and temporary) and their items (paths only + screenshots)
CREATE TABLE IF NOT EXISTS workspaces (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    is_temp INTEGER NOT NULL DEFAULT 0,
    domain_id TEXT NOT NULL DEFAULT 'graphic_packaging',
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workspace_items (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    item_type TEXT NOT NULL CHECK (item_type IN ('file', 'screenshot')),
    item_id TEXT NOT NULL,
    sort_order INTEGER NOT NULL DEFAULT 0,
    added_at TEXT NOT NULL,
    UNIQUE (workspace_id, item_type, item_id)
);

CREATE INDEX IF NOT EXISTS idx_workspace_items_item ON workspace_items(item_type, item_id);

CREATE TABLE IF NOT EXISTS links (
    id TEXT PRIMARY KEY,
    source_type TEXT NOT NULL CHECK (source_type IN ('file', 'page', 'object', 'screenshot')),
    source_id TEXT NOT NULL,
    target_type TEXT NOT NULL CHECK (target_type IN ('file', 'page', 'object', 'screenshot')),
    target_id TEXT NOT NULL,
    link_type TEXT NOT NULL CHECK (
        link_type IN (
            'same_job', 'same_brand_set', 'revision_of',
            'dai_punch_sheet_of', 'approved_version_of',
            'inspired_by', 'custom'
        )
    ),
    custom_label TEXT,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_links_source ON links(source_type, source_id);
CREATE INDEX IF NOT EXISTS idx_links_target ON links(target_type, target_id);

-- Phase 3: screenshots and editable vector annotations
CREATE TABLE IF NOT EXISTS screenshots (
    id TEXT PRIMARY KEY,
    file_id TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    page_id TEXT,
    title TEXT NOT NULL DEFAULT '',
    source_kind TEXT NOT NULL CHECK (source_kind IN ('clipboard', 'imported')),
    image_relpath TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    width_px INTEGER NOT NULL DEFAULT 0,
    height_px INTEGER NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_screenshots_file ON screenshots(file_id);

CREATE TABLE IF NOT EXISTS annotations (
    id TEXT PRIMARY KEY,
    screenshot_id TEXT NOT NULL REFERENCES screenshots(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (
        kind IN ('rect', 'ellipse', 'polygon', 'freehand', 'line', 'arrow', 'pointer', 'text', 'highlight')
    ),
    element_type TEXT NOT NULL DEFAULT '',
    geometry_json TEXT NOT NULL,
    style_json TEXT NOT NULL,
    number_index INTEGER,
    label TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    z_order INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_annotations_shot ON annotations(screenshot_id);

-- Phase 5: CDR page, layer, and object indexing
CREATE TABLE IF NOT EXISTS cdr_indexes (
    file_id TEXT PRIMARY KEY REFERENCES files(id) ON DELETE CASCADE,
    indexed_sha256 TEXT NOT NULL,
    indexed_at TEXT NOT NULL,
    corel_version TEXT NOT NULL DEFAULT '',
    page_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL CHECK (status IN ('ok', 'partial', 'failed')),
    error_log TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS cdr_pages (
    id TEXT PRIMARY KEY,
    file_id TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    page_index INTEGER NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    width_mm REAL NOT NULL DEFAULT 0,
    height_mm REAL NOT NULL DEFAULT 0,
    left_mm REAL NOT NULL DEFAULT 0,
    bottom_mm REAL NOT NULL DEFAULT 0,
    preview_relpath TEXT,
    label TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'unlabeled' CHECK (status IN ('unlabeled', 'in_progress', 'done')),
    review_flag TEXT NOT NULL DEFAULT 'ok' CHECK (review_flag IN ('ok', 'needs_review', 'missing_after_reindex')),
    UNIQUE (file_id, page_index)
);

CREATE TABLE IF NOT EXISTS cdr_layers (
    id TEXT PRIMARY KEY,
    page_id TEXT NOT NULL REFERENCES cdr_pages(id) ON DELETE CASCADE,
    order_index INTEGER NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    visible INTEGER NOT NULL DEFAULT 1,
    printable INTEGER NOT NULL DEFAULT 1,
    editable INTEGER NOT NULL DEFAULT 1
);

CREATE INDEX IF NOT EXISTS idx_cdr_layers_page ON cdr_layers(page_id);

CREATE TABLE IF NOT EXISTS cdr_objects (
    id TEXT PRIMARY KEY,
    file_id TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    page_id TEXT NOT NULL REFERENCES cdr_pages(id) ON DELETE CASCADE,
    layer_id TEXT REFERENCES cdr_layers(id) ON DELETE SET NULL,
    parent_object_id TEXT REFERENCES cdr_objects(id) ON DELETE SET NULL,
    static_id INTEGER,
    name TEXT NOT NULL DEFAULT '',
    shape_type TEXT NOT NULL DEFAULT '',
    element_type TEXT NOT NULL DEFAULT '',
    order_index INTEGER NOT NULL DEFAULT 0,
    bbox_mm_json TEXT NOT NULL DEFAULT '[]',
    rotation_deg REAL NOT NULL DEFAULT 0,
    fill_json TEXT NOT NULL DEFAULT '{}',
    outline_json TEXT NOT NULL DEFAULT '{}',
    text_preview TEXT,
    font_name TEXT,
    font_size_pt REAL,
    label TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    review_flag TEXT NOT NULL DEFAULT 'ok' CHECK (review_flag IN ('ok', 'needs_review', 'missing_after_reindex'))
);

CREATE INDEX IF NOT EXISTS idx_cdr_objects_file ON cdr_objects(file_id);
CREATE INDEX IF NOT EXISTS idx_cdr_objects_page ON cdr_objects(page_id);
CREATE INDEX IF NOT EXISTS idx_cdr_objects_static ON cdr_objects(file_id, static_id);

CREATE TABLE IF NOT EXISTS index_jobs (
    id TEXT PRIMARY KEY,
    file_id TEXT REFERENCES files(id) ON DELETE SET NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    corel_pid INTEGER,
    elapsed_ms INTEGER,
    status TEXT NOT NULL CHECK (status IN ('running', 'ok', 'failed', 'timeout', 'cancelled')),
    error_code TEXT,
    error_message TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_index_jobs_file ON index_jobs(file_id);

-- Domain-agnostic multi-format annotations (PDF pages, text line spans, media timestamps)
CREATE TABLE IF NOT EXISTS file_annotations (
    id TEXT PRIMARY KEY,
    file_id TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('pdf_page', 'text_span', 'media_timestamp')),
    anchor_json TEXT NOT NULL DEFAULT '{}',
    label TEXT NOT NULL DEFAULT '',
    tag TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    color TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_file_annotations_file ON file_annotations(file_id, kind);

-- Workflow Canvas (mapping only — never executes or modifies real files)
CREATE TABLE IF NOT EXISTS workflows (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    name TEXT NOT NULL,
    is_default INTEGER NOT NULL DEFAULT 1,
    job_id TEXT NOT NULL DEFAULT '',
    viewport_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_workflows_workspace ON workflows(workspace_id);

CREATE TABLE IF NOT EXISTS workflow_templates (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    template_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workflow_nodes (
    id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL REFERENCES workflows(id) ON DELETE CASCADE,
    node_kind TEXT NOT NULL DEFAULT 'file',
    ref_type TEXT NOT NULL DEFAULT 'file',
    ref_id TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    step_kind TEXT NOT NULL DEFAULT '',
    color TEXT NOT NULL DEFAULT '',
    x REAL NOT NULL DEFAULT 0,
    y REAL NOT NULL DEFAULT 0,
    width REAL NOT NULL DEFAULT 210,
    height REAL NOT NULL DEFAULT 74,
    meta_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_workflow_nodes_wf ON workflow_nodes(workflow_id);
CREATE INDEX IF NOT EXISTS idx_workflow_nodes_ref ON workflow_nodes(ref_type, ref_id);

CREATE TABLE IF NOT EXISTS workflow_edges (
    id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL REFERENCES workflows(id) ON DELETE CASCADE,
    source_node_id TEXT NOT NULL REFERENCES workflow_nodes(id) ON DELETE CASCADE,
    source_port TEXT NOT NULL DEFAULT 'out',
    target_node_id TEXT NOT NULL REFERENCES workflow_nodes(id) ON DELETE CASCADE,
    target_port TEXT NOT NULL DEFAULT 'in',
    label TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    style_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_workflow_edges_wf ON workflow_edges(workflow_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_workflow_edges_unique
    ON workflow_edges(workflow_id, source_node_id, source_port, target_node_id, target_port);

CREATE TABLE IF NOT EXISTS workflow_groups (
    id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL REFERENCES workflows(id) ON DELETE CASCADE,
    title TEXT NOT NULL DEFAULT 'Group',
    color TEXT NOT NULL DEFAULT '#0078D4',
    x REAL NOT NULL DEFAULT 0,
    y REAL NOT NULL DEFAULT 0,
    width REAL NOT NULL DEFAULT 320,
    height REAL NOT NULL DEFAULT 180,
    meta_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_workflow_groups_wf ON workflow_groups(workflow_id);
