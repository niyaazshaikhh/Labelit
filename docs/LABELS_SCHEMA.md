# `labels.jsonl` Schema (v0.2)

Every line in `labels.jsonl` is a standalone UTF-8 JSON object linked by stable UUIDs. This contract powers training agents and is emitted alongside `prompt.md` and `report.pdf` by **Save Prompt**.

## Common Guarantees

- **References vs Resources mode:**
  - In **References mode** (`mode: "references"`): `bundle_meta.library_root`, `file.rel_path`, and `file.abs_path_at_export` preserve the original file locations.
  - In **Resources mode** (`mode: "resources"`): **all paths are strictly relative** (`resources/<name>`, `images/<name>`). `bundle_meta.library_root` is `null`, `file.abs_path_at_export` is omitted, and resolved notes/mentions point only to relative copies so the whole folder can be moved anywhere with zero original paths inside.
- **Integrity:** Every `file` and `screenshot` record carries its `sha256` hex digest and `size_bytes`. Every bundle is verified after writing.
- **No silent loss:** Re-indexed CDR pages/objects (Phase 5) carry `review_flag` (`ok`, `needs_review`, or `missing_after_reindex`).
- **Editable vocabulary:** `element_type` comes from the user-editable `element_types` list. Custom label panel fields live under `labels.custom_fields`.
- **Note `@` references:** Raw notes persist stable UUID tokens `[[ref:<uuid>|<name>]]` (zero filesystem paths). `note_resolved` renders human-readable targets (original path in References mode, relative path in Resources mode), `note_mentions` lists resolved targets, and `link` records with `link_type: "note_mention"` preserve the full reference graph.
- **Coordinates:**
  - `object.bbox_mm` (Phase 5): `[x_mm, y_mm, width_mm, height_mm]` in CorelDRAW page millimetres.
  - `annotation.geometry`: image pixel coordinates relative to the clean image in `images/`.

## Record Types

| `record_type` | Key fields |
| --- | --- |
| `bundle_meta` | `schema_version` (`"0.2"`), `bundle_id`, `bundle_name`, `mode` (`"references"\|"resources"`), `exported_at`, `app_version`, `library_root` (`null` in resources mode), `included_originals`, `include_report_pdf`, `include_labels_jsonl` |
| `workspace` | `id`, `name`, `is_temp`, `status`, `labels` (`client_brand`, `product`, `design_type`, `production_type`, `approval_status`, `tags`, `custom_fields`), `note_raw`, `note_resolved`, `note_mentions` |
| `job` | `id`, `kind` (`"job"\|"group"`), `name`, `client_brand`, `status`, `note_raw`, `note_resolved`, `note_mentions`, `members` (`[{file_id, step_role}]`) |
| `file` | `id`, `name`, `ext`, `cdr_format`, `rel_path`, `abs_path_at_export` (omitted in resources mode), `resource_path` (resources mode), `size_bytes`, `sha256`, `missing`, `status`, `labels` (including `custom_fields`), `groups`, `step_roles`, `note_raw`, `note_resolved`, `note_mentions`, `clean_image`, `annotated_image` |
| `screenshot` | `id`, `title`, `source_kind`, `clean_image`, `annotated_image`, `sha256`, `size_bytes`, `width_px`, `height_px`, `crop`, `missing`, `note_raw`, `note_resolved`, `note_mentions` |
| `annotation` | `id`, `owner_kind` (`"screenshot"\|"file"`), `owner_id`, `kind`, `element_type`, `number_index`, `geometry`, `style`, `text_content`, `note` |
| `link` | `id`, `source_type`, `source_id`, `target_type`, `target_id`, `link_type`, `custom_label`, `note` (includes explicit `"note_mention"` links from `@` mentions) |
| `page` *(Phase 5)* | `id`, `file_id`, `page_index`, `name`, `width_mm`, `height_mm`, `preview_image`, `label`, `note`, `status`, `review_flag` |
| `object` *(Phase 5)* | `id`, `file_id`, `page_id`, `layer_name`, `parent_object_id`, `static_id`, `name`, `shape_type`, `element_type`, `bbox_mm`, `rotation_deg`, `fill`, `outline`, `text_preview`, `font_name`, `font_size_pt`, `label`, `note`, `review_flag` |

## Synthetic Example (Resources Mode — Portable Mini-Bundle)

```json
{"record_type":"bundle_meta","schema_version":"0.2","bundle_id":"b-20261228-001","bundle_name":"summer-cover-demo","mode":"resources","exported_at":"2026-12-28T20:30:00+05:30","app_version":"0.4.0","library_root":null,"included_originals":true,"include_report_pdf":true,"include_labels_jsonl":true}
{"record_type":"workspace","id":"w-0001","name":"Summer Cover","is_temp":false,"status":"in_progress","labels":{"client_brand":"Demo Brand","product":"notebook","design_type":"cover","production_type":"Sheet","approval_status":"in review","tags":["foil-ready"],"custom_fields":{"gsm":350}},"note_raw":"Use [[ref:f-1111|front_cover.cdr]] with [[ref:s-5555|Placement Ref]].","note_resolved":"Use `front_cover.cdr` (`resources/front_cover.cdr`) with `Placement Ref` (`images/01_placement-ref_marked.png`).","note_mentions":[{"target_type":"file","target_id":"f-1111","name":"front_cover.cdr","path":"resources/front_cover.cdr"},{"target_type":"screenshot","target_id":"s-5555","name":"Placement Ref","path":"images/01_placement-ref_marked.png"}]}
{"record_type":"job","id":"g-2222","kind":"job","name":"Summer Cover Job","client_brand":"Demo Brand","status":"in_progress","note_raw":"Main run","note_resolved":"Main run","note_mentions":[],"members":[{"file_id":"f-1111","step_role":"design"}]}
{"record_type":"file","id":"f-1111","name":"front_cover.cdr","ext":".cdr","cdr_format":"zip_cdr","rel_path":"resources/front_cover.cdr","resource_path":"resources/front_cover.cdr","size_bytes":1280,"sha256":"7af6e0492a942156dec46204274fe461f6bcbd96edc3209780d6d7d9d464bb84","missing":false,"status":"done","labels":{"client_brand":"Demo Brand","product":"notebook","design_type":"cover","production_type":"Sheet","approval_status":"approved","tags":["matte"],"custom_fields":{"gsm":350}},"groups":["Summer Cover Job"],"step_roles":{"g-2222":"design"},"note_raw":"Keep 5 mm bleed.","note_resolved":"Keep 5 mm bleed.","note_mentions":[],"clean_image":null,"annotated_image":null}
{"record_type":"screenshot","id":"s-5555","title":"Placement Ref","source_kind":"clipboard","clean_image":"images/01_placement-ref_clean.png","annotated_image":"images/01_placement-ref_marked.png","sha256":"0000000000000000000000000000000000000000000000000000000000000000","size_bytes":4210,"width_px":900,"height_px":500,"crop":null,"missing":false,"note_raw":"Check foil clearance.","note_resolved":"Check foil clearance.","note_mentions":[]}
{"record_type":"annotation","id":"a-6666","owner_kind":"screenshot","owner_id":"s-5555","kind":"rect","element_type":"foil area","number_index":1,"geometry":{"x1":135,"y1":285,"x2":560,"y2":350},"style":{"color":"#E63946","width":3},"text_content":"","note":"Raised foil zone."}
{"record_type":"link","id":"l-7777","source_type":"workspace","source_id":"w-0001","target_type":"file","target_id":"f-1111","link_type":"note_mention","custom_label":null,"note":"@ reference in note"}
```
