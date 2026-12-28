"""
SolidWorks 能力清单桥接映射（对齐 solidworks-automation/capabilities.yaml）。

作用：
1. 把 solidworks-automation/capabilities.yaml 中按领域能力 ID（如 `pack_and_go`、
   `part_and_features`、`surface_modeling`）声明的分级条目，精确映射到真实 MCP 工具名通配符，
   使 Loom 能力门禁在解包 `sw_call_tool(name=...)` 后无需手写重复清单即可生效。
2. 提供已安装技能目录 `~/.agents/skills/solidworks-automation/capabilities.yaml` 的安全发现。
"""

from __future__ import annotations

from pathlib import Path

# 能力 ID → SolidWorks / CadStudio MCP 真实工具名通配符
CAPABILITY_ID_TOOL_HINTS: dict[str, tuple[str, ...]] = {
    "part_and_features": (
        "solidworks_connect",
        "solidworks_new_document",
        "solidworks_open_document",
        "solidworks_save_document",
        "solidworks_create_basic_part",
        "solidworks_sketch_and_extrude",
        "solidworks_extrude_sketch",
        "solidworks_revolve",
        "solidworks_shell",
        "solidworks_pattern",
        "solidworks_mirror_feature",
        "solidworks_set_appearance",
        "solidworks_import_step_part",
        "design_spec_*",
    ),
    "holes_and_finishing": (
        "solidworks_create_hole_feature",
        "solidworks_inspect_hole_features",
        "solidworks_fillet",
        "solidworks_chamfer",
    ),
    "assembly_and_mates": (
        "solidworks_add_component",
        "solidworks_set_component_fixed",
        "solidworks_add_*_mate",
        "solidworks_interference_check",
    ),
    "export_delivery": (
        "solidworks_export_active",
        "solidworks_batch_export_files",
    ),
    "geometry_and_delivery_review": (
        "solidworks_health_check",
        "solidworks_lookup_api",
        "solidworks_list_*",
        "solidworks_mass_properties",
        "solidworks_bounding_box",
        "solidworks_inspect_native_geometry",
        "solidworks_review_active",
        "solidworks_addin_host_status",
        "cadstudio_resolve_backend",
        "cadstudio_read_artifact",
    ),
    "parameter_updates": (
        "solidworks_update_dimension",
        "solidworks_document_units",
    ),
    "custom_properties_and_bom": (
        "solidworks_set_custom_properties",
        "solidworks_export_assembly_bom",
    ),
    "pack_and_go": ("solidworks_pack_and_go*",),
    "configurations_and_design_tables": (
        "solidworks_create_configuration",
        "solidworks_activate_configuration",
        "solidworks_inspect_configurations",
    ),
    "motion_study": (
        "solidworks_add_rotary_motor",
        "solidworks_*motion_stud*",
    ),
    "drawings_and_bom": (
        "solidworks_generate_drawing",
        "solidworks_review_drawing",
        "solidworks_inspect_drawing",
    ),
    "headless_open_format_writing": ("cadstudio_write_open_format",),
    "dfm_checks": ("cadstudio_check_dfm", "cadstudio_check_drc", "cadstudio_list_drc_rules"),
    "surface_modeling": (
        "cadstudio_create_ocp_loft",
        "cadstudio_create_ocp_surface",
        "cadstudio_review_advanced_geometry",
        "solidworks_loft*",
        "sw_loft*",
    ),
    "simulation_and_fea": (
        "cadstudio_fea_preflight",
        "cadstudio_prepare_fea",
        "cadstudio_run_fea",
        "cadstudio_run_fea_convergence",
    ),
    "routing": ("cadstudio_routing_preflight", "cadstudio_check_routing"),
    "dxf_preview_scene": ("cadstudio_build_dxf_preview_scene",),
    "native_round_sweeps": (
        "solidworks_build_round_sweeps",
        "solidworks_replace_component_preserving_transform",
        "solidworks_exclude_reviewed_bodies",
    ),
    "sheet_metal": ("solidworks_sheet_metal*", "sw_sheet_metal*"),
    "weldments": ("solidworks_weldment*", "sw_weldment*"),
    "autocad_basic_drafting": ("autocad_*", "acad_*"),
}


def find_installed_skill_capabilities() -> list[tuple[Path, str]]:
    """发现用户目录已安装的垂直工程技能 capabilities.yaml（如 solidworks-automation）。"""
    found: list[tuple[Path, str]] = []
    home = Path.home()
    candidates = (
        (home / ".agents" / "skills" / "solidworks-automation" / "capabilities.yaml", "skill:solidworks-automation/capabilities.yaml"),
        (home / ".openclaw" / "skills" / "solidworks-automation" / "capabilities.yaml", "skill:solidworks-automation/capabilities.yaml"),
    )
    seen: set[str] = set()
    for p, label in candidates:
        if p.is_file():
            rp = str(p.resolve())
            if rp not in seen:
                seen.add(rp)
                found.append((p, label))
    return found
