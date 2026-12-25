---
name: solidworks-mcp
description: 通过 Loom 的 SolidWorks MCP 网关（sw_search_tools / sw_describe_tool / sw_call_tool）执行 CAD 建模、装配、孔槽检查、DFM/DRC 与工程图导出时使用。
---

# SolidWorks MCP 操作规范（Loom 网关模式）

Loom 中的 SolidWorks MCP 以**三工具网关**形态挂载（避免一次性塞入 60+ 个 Schema 污染主上下文）：

- `mcp__solidworks__sw_search_tools(query, limit)`：按中英文 CAD 术语检索内部工具与副作用等级（`effect`: `read` / `write`），**只搜索不执行**；
- `mcp__solidworks__sw_describe_tool(name)`：获取目标工具完整参数 Schema（多为 `additionalProperties: false`，不可猜测字段）；
- `mcp__solidworks__sw_call_tool(name, arguments, document_target)`：按名字执行具体 CAD / CadStudio 工具。

## 1. 标准三步工作流（强制）

1. **先搜后查再调**：`sw_search_tools` → `sw_describe_tool` → `sw_call_tool`。禁止未看 Schema 直接猜测参数调用 `sw_call_tool`。
2. **只读会话边界（`read-only`）**：Loom 对 `sw_call_tool` 配有参数级前置守卫——`read-only` 模式下仅放行 `effect == "read"` 的测量/检查/检索类工具（如 `solidworks_mass_properties`、`solidworks_inspect_hole_features`），写入/建模类操作（`effect == "write"`）会被直接拦截；修改模型请使用 `workspace-write` / `full-access` / `desktop` 模式。
3. **传参精确，注意单位**：严格按 `sw_describe_tool` 返回字段名、类型与单位传入（区分毫米 `mm` 与米 `m`，以每个工具 Schema 说明为准）。

## 2. 常用内部工具速查

| 场景 | 常用工具名 | 典型前提 / 说明 |
|---|---|---|
| 建模 | `solidworks_sketch_and_extrude`、`solidworks_revolve`、`solidworks_fillet`、`solidworks_chamfer`、`solidworks_shell`、`solidworks_create_hole_feature`、`solidworks_pattern`、`solidworks_mirror_feature` | 需要 SolidWorks 已运行且有活动文档 |
| 装配 | `solidworks_add_component`、`solidworks_interference_check`、`solidworks_pack_and_go_tool` | 注意装配体上下文与路径存在性 |
| 测量 / 质检 | `solidworks_mass_properties`、`solidworks_bounding_box`、`solidworks_document_units`、`solidworks_inspect_hole_features`、`solidworks_inspect_configurations` | 多为 `read`，可在 `read-only` 下查询 |
| 无头 / 中性文档 | `cadstudio_check_drc`、`cadstudio_check_dfm`、`cadstudio_write_open_format`、`cadstudio_read_artifact`、`cadstudio_resolve_backend` | 处理中性 JSON / STEP 等，无 SolidWorks GUI 也可执行 |
| 工程图与导出 | `solidworks_batch_export_files`、`solidworks_export_assembly_bom`、`solidworks_gdt_annotation`、`solidworks_generate_drawing` | 导出前先确保重建（ForceRebuild）且保存 |
| 属性与配置 | `solidworks_create_configuration`、`solidworks_activate_configuration`、`solidworks_update_dimension`、`solidworks_set_custom_properties` | 已有文档多配置时核对激活配置名 |

## 3. 执行纪律与故障恢复

1. **串行执行 COM 调用**：SolidWorks COM 为单实例 STA 模型，禁止用 `spawn_parallel` 同时向 SolidWorks 发起多个写操作，避免 COM 状态锁冲突。
2. **明确区分依赖是否运行**：如果返回提示 `SLDWORKS` 未运行或无活动文档，立即向用户说明前提或改走无头 `cadstudio_*` / 开放格式路径，不要无意义重复调用。
3. **视觉与证据复核**：
   - 生成或修改模型后，优先导出预览图 / 工程图并用 `view_image`、`capture_screen` 或 MCP 直接返回的图片确认几何、方向与标注无误（开启 `main_vision` 后图片直接进入主对话上下文）；
   - 未通过几何检查或重建失败前，不得声称建模完成。
4. **MCP 超时或断连处理**：工具超时后，Server 会被标记为 `failed` 以防卡死后续请求；切勿盲目循环重试，应提示用户（或通过 `POST /api/mcp/solidworks/restart`）重启 `solidworks` MCP Server 后再继续。
