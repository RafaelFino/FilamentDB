#!/usr/bin/env python3
"""
build.py â Pipeline unificado do FilamentDB.

Executa todas as etapas:
  1. Cria schema do banco SQLite
  2. Popula filamentos a partir dos YAMLs em data/
  3. Gera perfis de processo via heranÃ§a (process-base/)
  4. Exporta perfis de filamento para Creality-Print/filaments/
  5. Exporta perfis de processo para Creality-Print/process/

Uso:
  python build.py              # pipeline completa
  python build.py --only-db    # apenas banco (sem export)
  python build.py --only-export # apenas export (banco jÃ¡ existe)
"""

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

import yaml

ROOT_DIR = Path(__file__).resolve().parent
# Garante que o pacote src seja importÃ¡vel e carrega config.env no os.environ
# antes de resolver qualquer path (fonte Ãºnica de verdade compartilhada com o app).
sys.path.insert(0, str(ROOT_DIR))
from src import config  # noqa: E402

config.load()

# Banco principal: caminho resolvido pela configuração central.
# DB_PATH vazio/ausente cai no default de config.py (data/filament.db).
DB_PATH = Path(config.get("DB_PATH")).expanduser()
DB_PATH.parent.mkdir(parents=True, exist_ok=True)
DATA_DIR = ROOT_DIR / "filament-data"
MATERIAL_DATA_PATH = ROOT_DIR / "material-data" / "materials.yaml"
PROCESS_BASE_DIR = ROOT_DIR / "process-base"
EXPORT_FILAMENTS_DIR = ROOT_DIR / "Creality-Print" / "filaments"
EXPORT_PROCESS_DIR = ROOT_DIR / "Creality-Print" / "process"
EXPORT_ORCA_FILAMENTS_DIR = ROOT_DIR / "OrcaSlicer" / "filament"
EXPORT_ORCA_PROCESS_DIR = ROOT_DIR / "OrcaSlicer" / "process"
DEVICES_DIR = PROCESS_BASE_DIR / "devices"

PRESERVED_PROFILE_IDS = {}

def catalog_source_hash():
    h = hashlib.sha256()
    for path in sorted(DATA_DIR.glob("*.yaml")):
        h.update(path.name.encode("utf-8"))
        h.update(path.read_bytes())
    return h.hexdigest()


# =============================================================================
# HELPERS
# =============================================================================

def info(msg):
    print(f"\033[0;32m[INFO]\033[0m  {msg}")


def warn(msg):
    print(f"\033[1;33m[WARN]\033[0m  {msg}")


def error(msg):
    print(f"\033[0;31m[ERROR]\033[0m {msg}", file=sys.stderr)
    sys.exit(1)


def load_json(filepath):
    with open(filepath, "r", encoding="utf-8") as f:
        return json.load(f)


def safe_filename(text):
    return text.replace(" ", "_").replace("/", "-").replace("\\", "-")


def normalize_key_part(value):
    import unicodedata
    text = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"\s+", " ", text.strip().lower())
    return text


def make_filament_key(material, manufacturer, model):
    return "|".join(normalize_key_part(x) for x in (material, manufacturer, model))


# =============================================================================
# STEP 1: CREATE SCHEMA
# =============================================================================

def create_schema():
    """Cria (ou recria) o banco de dados com todas as tabelas."""
    info("Criando schema do banco de dados...")

    global PRESERVED_PROFILE_IDS
    PRESERVED_PROFILE_IDS = {}
    if Path(DB_PATH).exists():
        try:
            old = sqlite3.connect(DB_PATH)
            old.row_factory = sqlite3.Row
            try:
                rows = old.execute("""SELECT fp.id, fp.profile_name, fp.commercial_name, fp.line, m.name AS material, mf.name AS manufacturer
                                     FROM filament_profiles fp
                                     JOIN materials m ON m.id=fp.material_id
                                     JOIN manufacturers mf ON mf.id=fp.manufacturer_id""").fetchall()
                PRESERVED_PROFILE_IDS = {
                    make_filament_key(r["material"], r["manufacturer"], r["line"] or r["commercial_name"]): r["id"]
                    for r in rows
                }
            finally:
                old.close()
            info(f"IDs preservados por filament_key: {len(PRESERVED_PROFILE_IDS)} perfis")
        except sqlite3.Error:
            PRESERVED_PROFILE_IDS = {}
        Path(DB_PATH).unlink()

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("PRAGMA foreign_keys = ON;")

    cur.execute("""
    CREATE TABLE build_metadata (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    """)

    cur.execute("""
    CREATE TABLE manufacturers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE,
        country TEXT,
        website TEXT,
        notes TEXT
    );""")

    cur.execute("""
    CREATE TABLE materials (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE,
        description TEXT,
        average_cost INTEGER DEFAULT 50,
        difficulty INTEGER DEFAULT 50,
        strength INTEGER DEFAULT 50,
        flexibility INTEGER DEFAULT 50,
        temperature_resistance INTEGER DEFAULT 50,
        uv_resistance INTEGER DEFAULT 50,
        food_safe INTEGER DEFAULT 0,
        indoor INTEGER DEFAULT 1,
        outdoor INTEGER DEFAULT 0,
        abrasive INTEGER DEFAULT 0,
        requires_enclosure INTEGER DEFAULT 0,
        recommended_nozzle_temp INTEGER,
        recommended_bed_temp INTEGER,
        notes TEXT
    );""")

    cur.execute("""
    CREATE TABLE filament_profiles (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        manufacturer_id INTEGER NOT NULL,
        material_id INTEGER NOT NULL,
        filament_key TEXT NOT NULL UNIQUE,
        commercial_name TEXT NOT NULL,
        profile_name TEXT NOT NULL UNIQUE,
        printer_model TEXT DEFAULT 'Creality K2 Combo',
        nozzle_size REAL DEFAULT 0.4,
        inherits TEXT,
        base_id TEXT DEFAULT 'GFSA04',
        creality_print_version TEXT DEFAULT '7.0',
        nozzle_temp_initial INTEGER,
        nozzle_temp_min INTEGER,
        nozzle_temp_max INTEGER,
        bed_temp_initial INTEGER,
        bed_temp INTEGER,
        textured_bed_initial INTEGER,
        textured_bed INTEGER,
        flow_ratio REAL DEFAULT 1.0,
        max_volumetric_speed REAL,
        profile_version INTEGER DEFAULT 1,
        confidence INTEGER DEFAULT 50,
        line TEXT,
        line_description TEXT,
        line_positioning TEXT,
        line_target_use TEXT,
        line_tier TEXT,
        line_category TEXT,
        line_finish TEXT,
        line_skill_level TEXT,
        line_color_options TEXT,
        color TEXT,
        surface_finish TEXT,
        recommendation TEXT,
        diameter REAL DEFAULT 1.75,
        density REAL,
        drying_temperature INTEGER,
        drying_time REAL,
        notes TEXT,
        tracking INTEGER DEFAULT 0,
        export_enabled INTEGER DEFAULT 0,
        active INTEGER DEFAULT 1,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(manufacturer_id) REFERENCES manufacturers(id),
        FOREIGN KEY(material_id) REFERENCES materials(id)
    );""")

    cur.execute("""
    CREATE TABLE filament_variants (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        filament_id INTEGER NOT NULL,
        sku TEXT,
        color_name TEXT,
        hex_color TEXT,
        rgb_r INTEGER,
        rgb_g INTEGER,
        rgb_b INTEGER,
        finish TEXT,
        diameter_mm REAL DEFAULT 1.75,
        weight_g INTEGER DEFAULT 1000,
        dry_temp INTEGER,
        dry_hours REAL,
        recommended_use TEXT,
        notes TEXT,
        status TEXT DEFAULT 'Active',
        FOREIGN KEY(filament_id) REFERENCES filament_profiles(id)
    );""")

    cur.execute("""
    CREATE TABLE process_profiles (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        material_id INTEGER NOT NULL,
        device_id TEXT NOT NULL DEFAULT 'k2',
        profile_name TEXT NOT NULL UNIQUE,
        profile_type TEXT NOT NULL,
        layer_height REAL,
        initial_layer_height REAL,
        inner_wall_speed REAL,
        outer_wall_speed REAL,
        sparse_infill_speed REAL,
        internal_solid_infill_speed REAL,
        top_surface_speed REAL,
        initial_layer_speed REAL,
        travel_speed REAL,
        support_speed REAL,
        gap_infill_speed REAL,
        default_acceleration INTEGER,
        inner_wall_acceleration INTEGER,
        outer_wall_acceleration INTEGER,
        top_surface_acceleration INTEGER,
        wall_loops INTEGER,
        wall_generator TEXT,
        wall_sequence TEXT,
        sparse_infill_density TEXT,
        sparse_infill_pattern TEXT,
        internal_solid_infill_pattern TEXT,
        infill_combination INTEGER,
        top_surface_pattern TEXT,
        bottom_surface_pattern TEXT,
        top_shell_layers INTEGER,
        bottom_shell_layers INTEGER,
        top_shell_thickness REAL,
        bottom_shell_thickness REAL,
        enable_support INTEGER,
        support_type TEXT,
        support_on_build_plate_only INTEGER,
        support_top_z_distance REAL,
        support_interface_spacing REAL,
        support_interface_top_layers INTEGER,
        support_object_xy_distance REAL,
        support_xy_overrides_z TEXT,
        support_critical_regions_only INTEGER DEFAULT 1,
        brim_width REAL,
        brim_object_gap REAL,
        ironing_type TEXT,
        ironing_speed REAL,
        ironing_flow TEXT,
        ironing_spacing REAL,
        ironing_pattern TEXT,
        ironing_angle TEXT,
        seam_position TEXT,
        seam_gap TEXT,
        seam_slope_type TEXT,
        seam_slope_conditional INTEGER DEFAULT 0,
        seam_slope_entire_loop INTEGER DEFAULT 0,
        seam_slope_inner_walls INTEGER DEFAULT 0,
        seam_slope_min_length INTEGER DEFAULT 20,
        seam_slope_start_height INTEGER DEFAULT 0,
        seam_slope_steps INTEGER DEFAULT 10,
        staggered_inner_seams INTEGER DEFAULT 0,
        role_based_wipe_speed INTEGER DEFAULT 0,
        wipe_on_loops INTEGER DEFAULT 0,
        enable_prime_tower INTEGER DEFAULT 1,
        prime_tower_width INTEGER DEFAULT 35,
        prime_tower_brim_width INTEGER DEFAULT 3,
        prime_volume INTEGER DEFAULT 45,
        flush_into_infill INTEGER DEFAULT 1,
        flush_into_objects INTEGER DEFAULT 0,
        flush_into_support INTEGER DEFAULT 1,
        flush_multiplier REAL DEFAULT 0.8,
        single_extruder_multi_material_priming TEXT,
        wiping_volumes_extruders TEXT,
        wipe_tower_bridging TEXT,
        wipe_tower_cone_angle TEXT,
        wipe_tower_extra_spacing TEXT,
        wipe_tower_no_sparse_layers TEXT,
        wipe_tower_rotation_angle TEXT,
        prime_tower_enhance_type TEXT,
        ooze_prevention TEXT,
        zaa_enabled TEXT,
        zaa_minimize_perimeter_height TEXT,
        zaa_min_z TEXT,
        printer_model TEXT DEFAULT 'Creality K2 Combo',
        nozzle_size REAL DEFAULT 0.4,
        base_id TEXT DEFAULT 'GP004',
        inherits TEXT,
        version TEXT DEFAULT '26.4.28.18',
        description TEXT,
        notes TEXT,
        active INTEGER DEFAULT 1,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(material_id) REFERENCES materials(id)
    );""")

    cur.execute("CREATE INDEX idx_filament_material ON filament_profiles(material_id);")
    cur.execute("CREATE INDEX idx_filament_manufacturer ON filament_profiles(manufacturer_id);")
    cur.execute("CREATE INDEX idx_variant_filament ON filament_variants(filament_id);")
    cur.execute("CREATE INDEX idx_process_material ON process_profiles(material_id);")
    cur.execute("CREATE INDEX idx_process_type ON process_profiles(profile_type);")

    conn.commit()
    conn.close()
    info(f"Schema criado: {DB_PATH}")


# =============================================================================
# STEP 2: SEED FILAMENTS
# =============================================================================

# =============================================================================
# Material definitions + derived confidence
# =============================================================================

def load_material_defs():
    """Carrega as propriedades canÃ´nicas dos materiais (material-data/materials.yaml).

    Este arquivo Ã© a fonte de verdade das propriedades mecÃ¢nicas. Se faltar, o build
    FALHA em vez de cair em defaults silenciosos â do contrÃ¡rio um deploy no server
    (git pull sem o arquivo versionado) geraria um banco com todos os materiais em
    50/50 sem nenhum aviso, corrompendo a base sem quebrar visivelmente.
    """
    if not MATERIAL_DATA_PATH.exists():
        error(f"material-data nÃ£o encontrado em {MATERIAL_DATA_PATH}. "
              f"Este arquivo Ã© obrigatÃ³rio e deve estar versionado no git. "
              f"Verifique se 'material-data/materials.yaml' foi commitado.")
    with open(MATERIAL_DATA_PATH, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    materials = data.get("materials", {})
    if not materials:
        error(f"material-data em {MATERIAL_DATA_PATH} estÃ¡ vazio ou malformado "
              f"(sem chave 'materials'). Build abortado para nÃ£o corromper a base.")
    return materials


def skill_level_from_difficulty(difficulty):
    """Deriva skill_level normalizado a partir do difficulty (0-100) da linha.

    Faixas: beginner (0-40), intermediate (41-65), advanced (66-100).
    Retorna None se difficulty ausente, mantendo o campo opcional.
    """
    if difficulty is None:
        return None
    d = int(difficulty)
    if d <= 40:
        return "beginner"
    if d <= 65:
        return "intermediate"
    return "advanced"


def derive_confidence(material_name, manufacturer_name, profile, material_defs):
    """Deriva o confidence (0-100) de fatores objetivos e rastreÃ¡veis.

    confidence = base_material (maturidade/facilidade do polÃ­mero)
               + bonus/penalidade por riqueza de dados tecnicos (datasheet)

    Semantica: completude/maturidade do DADO do perfil. NAO e exibido como
    score de ranking e NAO entra no overall (ver src/services.py::_calc_score).
    Sem fator subjetivo de marca: apenas maturidade do polimero + specs
    presentes. manufacturer_name e mantido na assinatura (chamada posicional)
    mas nao influencia o resultado. Clamp 40-95.
    """
    mdef = material_defs.get(material_name, {})
    base = mdef.get("confidence_base", 65)

    # Riqueza de dados tÃ©cnicos: presenÃ§a de specs indica fonte confiÃ¡vel.
    tech_keys = ("density", "glass_transition_temp", "diameter_tolerance",
                 "tensile_strength_mpa", "heat_deflection_temp",
                 "flexural_strength_mpa", "drying_temperature")
    tech_count = sum(1 for k in tech_keys if profile.get(k) is not None)
    if tech_count >= 3:
        data_adj = 3
    elif tech_count == 0:
        data_adj = -5
    else:
        data_adj = 0

    return max(40, min(95, base + data_adj))


def seed_filaments():
    """Importa perfis de filamentos dos YAMLs em data/."""
    info("Importando filamentos de filament-data/*.yaml...")

    material_defs = load_material_defs()

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    def get_or_create_manufacturer(name, country=None, website=None):
        cur.execute("SELECT id FROM manufacturers WHERE name = ?", (name,))
        row = cur.fetchone()
        if row:
            return row[0]
        cur.execute("INSERT INTO manufacturers(name, country, website) VALUES (?, ?, ?)",
                    (name, country, website))
        return cur.lastrowid

    def get_or_create_material(name):
        cur.execute("SELECT id FROM materials WHERE name = ?", (name,))
        row = cur.fetchone()
        if row:
            return row[0]
        # Propriedades canÃ´nicas do polÃ­mero (material-data/materials.yaml).
        # Fallback para 50/neutro se o material nÃ£o estiver definido.
        m = material_defs.get(name, {})
        cur.execute("""
            INSERT INTO materials(name, description, average_cost, difficulty, strength,
                flexibility, temperature_resistance, uv_resistance, food_safe,
                indoor, outdoor, abrasive, requires_enclosure,
                recommended_nozzle_temp, recommended_bed_temp, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            name,
            m.get("description", ""),
            m.get("average_cost", 50),
            # difficulty: inverso da facilidade (confidence_base). FÃ¡cil -> difficulty baixa.
            max(0, min(100, 100 - m.get("confidence_base", 50))),
            m.get("strength", 50),
            m.get("flexibility", 50),
            m.get("temp_resist", 50),
            m.get("uv_resist", 50),
            m.get("food_safe", 0),
            m.get("indoor", 1),
            m.get("outdoor", 0),
            m.get("abrasive", 0),
            m.get("requires_enclosure", 0),
            m.get("recommended_nozzle_temp", 220),
            m.get("recommended_bed_temp", 60),
            (m.get("notes") or "").strip(),
        ))
        return cur.lastrowid

    def get_inherits_for_material(material_name):
        """Deriva o 'inherits' do Creality Print baseado no material."""
        mapping = {
            # Os nomes DEVEM existir como preset de sistema do Creality Print
            # (verificados em .../system/Creality/filament/). inherits para um
            # preset inexistente => "can not find parent" no log e o filamento
            # fica quarentenado/invisivel. Ver steering slicer-compat.md.
            "PLA": "Hyper PLA @Creality K2 0.4 nozzle",
            "PETG": "Hyper PETG @Creality K2 0.4 nozzle",
            "PETG CF": "Hyper PETG-CF @Creality K2 0.4 nozzle",
            "ABS": "CR-ABS @Creality K2 0.4 nozzle",
            "ASA": "Generic ASA @Creality K2 0.4 nozzle",
            "TPU": "CR-TPU @Creality K2 0.4 nozzle",
            "SUPPORT": "Generic Support @Creality K2 0.4 nozzle",
        }
        return mapping.get(material_name, "Hyper PLA @Creality K2 0.4 nozzle")

    def insert_profile(manufacturer_id, material_id, profile, material_name, manufacturer_name):
        inherits = profile.get("inherits", get_inherits_for_material(material_name))
        confidence = derive_confidence(material_name, manufacturer_name, profile, material_defs)
        model = profile.get("line") or profile["commercial_name"]
        filament_key = make_filament_key(material_name, manufacturer_name, model)
        existing_id = PRESERVED_PROFILE_IDS.get(filament_key)
        # Só reutiliza o id preservado se ele ainda estiver livre no novo banco.
        # Quando novos perfis são adicionados aos YAMLs, o autoincrement pode ter
        # ocupado um id que um perfil preservado esperava — misturar id explícito
        # com autoincrement causava colisão de PK e um INSERT OR IGNORE silencioso
        # (perfil sumia do banco). Nesse caso, deixamos o autoincrement decidir.
        if existing_id is not None:
            taken = cur.execute(
                "SELECT 1 FROM filament_profiles WHERE id = ?", (existing_id,)
            ).fetchone()
            if taken:
                existing_id = None
        columns = "id, " if existing_id is not None else ""
        id_value = (existing_id,) if existing_id is not None else ()
        cur.execute(f"""
            INSERT OR IGNORE INTO filament_profiles({columns}manufacturer_id, material_id, filament_key, commercial_name, profile_name,
                printer_model, nozzle_size, inherits, base_id, creality_print_version,
                nozzle_temp_initial, nozzle_temp_min, nozzle_temp_max,
                bed_temp_initial, bed_temp, flow_ratio, max_volumetric_speed,
                profile_version, confidence, line, line_description, line_positioning,
                line_target_use, line_tier, line_category, line_finish, line_skill_level,
                line_color_options, color, surface_finish,
                recommendation, diameter, density, drying_temperature, drying_time,
                notes, tracking, export_enabled, active)
            VALUES ({"?, " if existing_id is not None else ""}?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, id_value + (
            manufacturer_id, material_id, filament_key,
            profile["commercial_name"], profile["profile_name"],
            profile.get("printer_model", "Creality K2 Combo"),
            profile.get("nozzle_size", 0.4),
            inherits,
            profile.get("base_id", "GFSA04"),
            profile.get("version", "7.0"),
            profile["nozzle"]["initial"], profile["nozzle"]["min"], profile["nozzle"]["max"],
            profile["bed"]["initial"], profile["bed"]["temp"],
            profile.get("flow_ratio", 1.0), profile.get("max_volumetric_speed", 12),
            profile.get("profile_version", 1), confidence,
            profile.get("line"), profile.get("line_description"),
            profile.get("line_positioning"), profile.get("line_target_use"),
            profile.get("line_tier"), profile.get("line_category"),
            profile.get("line_finish"), profile.get("line_skill_level"),
            json.dumps(profile.get("line_color_options", []), ensure_ascii=False)
                if profile.get("line_color_options") is not None else None,
            profile.get("color"), profile.get("surface_finish"),
            profile.get("recommendation"), profile.get("diameter"),
            profile.get("density"), profile.get("drying_temperature"),
            profile.get("drying_time"), profile.get("notes", ""),
            profile.get("tracking", 0),
            int(bool(profile.get("export", False))),
            profile.get("active", 1),
        ))
        # filament_key is the stable natural identity of a profile. Multiple source
        # records may describe the same material/manufacturer/line; merge them into
        # the same profile instead of violating the UNIQUE constraint.
        cur.execute("SELECT id FROM filament_profiles WHERE filament_key = ?", (filament_key,))
        row = cur.fetchone()
        if row:
            profile_id = row[0]
        else:
            raise RuntimeError(f"Filament profile was not created: {filament_key}")

        for variant in profile.get("variants", []):
            rgb = variant.get("rgb")
            cur.execute("""
                INSERT INTO filament_variants(
                    filament_id, sku, color_name, hex_color,
                    rgb_r, rgb_g, rgb_b, finish, diameter_mm, weight_g,
                    dry_temp, dry_hours, recommended_use, notes, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                profile_id, variant.get("sku"),
                variant.get("color_name") or variant.get("color"),
                variant.get("hex"),
                rgb[0] if rgb and len(rgb) >= 3 else None,
                rgb[1] if rgb and len(rgb) >= 3 else None,
                rgb[2] if rgb and len(rgb) >= 3 else None,
                variant.get("finish"), variant.get("diameter_mm", 1.75),
                variant.get("weight_g", 1000), variant.get("dry_temp"),
                variant.get("dry_hours"), variant.get("recommended_use"),
                variant.get("notes"), variant.get("status", "Active"),
            ))

    count = 0
    for file in sorted(DATA_DIR.glob("*.yaml")):
        with open(file, "r") as f:
            data = yaml.safe_load(f)

        manufacturer_name = data["manufacturer"]["name"]
        manufacturer_id = get_or_create_manufacturer(
            manufacturer_name,
            data["manufacturer"].get("country"),
            data["manufacturer"].get("website"),
        )

        line_map = {line_def["name"]: line_def for line_def in data.get("lines", []) if "name" in line_def}

        for material_name, material_block in data["materials"].items():
            material_id = get_or_create_material(material_name)
            for profile in material_block["profiles"]:
                line_name = profile.get("line")
                line_def = line_map.get(line_name, {})
                profile["line_description"] = line_def.get("description")
                profile["line_positioning"] = line_def.get("positioning")
                profile["line_target_use"] = line_def.get("target_use")
                profile["line_tier"] = line_def.get("tier")
                profile["line_category"] = line_def.get("category")
                profile["line_finish"] = line_def.get("finish")
                # Price intelligence tracking is explicitly opt-in at the line level.
                # It is additionally restricted to the monitored PLA/PETG materials.
                profile["tracking"] = int(
                    bool(line_def.get("tracking", False)) and material_name in {"PLA", "PETG"}
                )
                profile["line_skill_level"] = skill_level_from_difficulty(
                    line_def.get("difficulty")
                )
                profile["line_color_options"] = line_def.get("color_options")
                if "color" not in profile:
                    profile["color"] = material_name
                if "surface_finish" not in profile:
                    profile["surface_finish"] = "Standard"

                # Gerar profile_name no formato: "Material - Fabricante - Linha"
                # Ex: "PLA - Voolt3D - Velvet", "PETG - Sunlu - High Speed"
                # Usa commercial_name sem o prefixo do material como identificador
                commercial = profile["commercial_name"]
                # Remove prefixo do material (ex: "PLA Velvet" -> "Velvet", "PETG CF" -> "CF")
                suffix = re.sub(rf"^{re.escape(material_name)}\s*", "", commercial).strip()
                if not suffix:
                    suffix = "Standard"
                profile["profile_name"] = f"{material_name} - {manufacturer_name} - {suffix}"

                insert_profile(manufacturer_id, material_id, profile, material_name, manufacturer_name)
                count += 1

    conn.execute("INSERT OR REPLACE INTO build_metadata(key,value) VALUES(?,?)", ("catalog_source_hash", catalog_source_hash()))
    conn.execute("INSERT OR REPLACE INTO build_metadata(key,value) VALUES(?,?)", ("catalog_built_at", time.strftime("%Y-%m-%dT%H:%M:%S%z")))
    conn.commit()
    conn.close()
    info(f"Filamentos importados: {count} perfis")


# =============================================================================
# STEP 3: SEED PROCESSES
# =============================================================================

PROFILE_MULTIPLIERS = {
    # Todos os tipos (exceto o órfão factory) têm quality_speed: os campos
    # visíveis (outer/top/1ª camada/gap) nunca ficam mais rápidos que o Standard,
    # exceto Fast. field_multipliers sobrescreve o multiplicador de um campo
    # específico (sparse: maior consumidor de volume em Strong/Safe/LW).
    "fast": {"speed": 1.15, "accel": 1.25, "quality_speed": 0.75},
    "economy": {"speed": 1.0, "accel": 1.0, "quality_speed": 0.5},
    "standard": {"speed": 1.0, "accel": 1.0, "quality_speed": 0.5},
    "strong": {"speed": 0.60, "accel": 0.75, "quality_speed": 0.45,
               "field_multipliers": {"sparse_infill_speed": 0.50}},
    "detail": {"speed": 0.80, "accel": 0.75, "quality_speed": 0.45},
    "safe": {"speed": 0.55, "accel": 0.60, "quality_speed": 0.40,
             "field_multipliers": {"sparse_infill_speed": 0.45}},
    # Aeromodel-oriented types: leves, estrutura reduzida. Mesma velocidade
    # realista do Strong; a diferença está na estrutura (walls/infill).
    "lw-extreme": {"speed": 0.60, "accel": 0.75, "quality_speed": 0.50,
                   "field_multipliers": {"sparse_infill_speed": 0.50}},
    "lw-structure": {"speed": 0.60, "accel": 0.75, "quality_speed": 0.50,
                     "field_multipliers": {"sparse_infill_speed": 0.50}},
    # Factory: perfil de fábrica conservador, velocidade reduzida.
    "factory": {"speed": 0.65, "accel": 0.65},
}

# Display names for profile types. Hyphenated ids (lw-extreme) would be mangled
# by str.capitalize() ("Lw-extreme"), so they get an explicit mapping; everything
# else falls back to per-segment capitalization, which equals .capitalize() for
# single-word ids (zero regression).
PROFILE_TYPE_DISPLAY = {
    "lw-extreme": "LW-Extreme",
    "lw-structure": "LW-Structure",
}


def profile_type_display(pt):
    return PROFILE_TYPE_DISPLAY.get(pt) or "-".join(s.capitalize() for s in pt.split("-"))

# Fields where lower speed actually improves visible quality or print reliability.
# These use 'quality_speed' multiplier when available (todos os tipos exceto o órfão factory).
# All other speed fields use the regular 'speed' multiplier.
QUALITY_SPEED_FIELDS = {
    "outer_wall_speed", "top_surface_speed", "initial_layer_speed",
    "gap_infill_speed",
}

# Nozzle diameter and default line width (kept for reference)
NOZZLE_DIAMETER = 0.4
DEFAULT_LINE_WIDTH = 0.45  # Typical line width for 0.4mm nozzle

# NOTE: Volumetric flow limiting is handled by the slicer at runtime via
# filament_max_volumetric_speed in each filament profile. Process profiles
# define target speeds for the printer/profile_type combination.

SPEED_FIELDS = [
    "inner_wall_speed", "outer_wall_speed", "sparse_infill_speed",
    "internal_solid_infill_speed", "top_surface_speed", "initial_layer_speed",
    "travel_speed", "support_speed", "gap_infill_speed",
]
ACCEL_FIELDS = [
    "default_acceleration", "inner_wall_acceleration",
    "outer_wall_acceleration", "top_surface_acceleration",
]

BOOL_COLUMNS = {"enable_support", "support_on_build_plate_only", "support_critical_regions_only",
                "enable_prime_tower", "flush_into_infill", "flush_into_objects", "flush_into_support",
                "seam_slope_conditional", "seam_slope_entire_loop", "seam_slope_inner_walls",
                "staggered_inner_seams", "role_based_wipe_speed", "wipe_on_loops"}
INT_COLUMNS = {
    "default_acceleration", "inner_wall_acceleration", "outer_wall_acceleration",
    "top_surface_acceleration", "wall_loops", "infill_combination",
    "top_shell_layers", "bottom_shell_layers", "support_interface_top_layers",
    "prime_tower_width", "prime_tower_brim_width", "prime_volume",
    "seam_slope_min_length", "seam_slope_start_height", "seam_slope_steps",
}
FLOAT_COLUMNS = {
    "inner_wall_speed", "outer_wall_speed", "sparse_infill_speed",
    "internal_solid_infill_speed", "top_surface_speed", "initial_layer_speed",
    "travel_speed", "support_speed", "gap_infill_speed",
    "top_shell_thickness", "bottom_shell_thickness", "support_top_z_distance",
    "support_interface_spacing", "support_object_xy_distance", "brim_width", "brim_object_gap",
    "flush_multiplier", "ironing_speed", "ironing_spacing",
}


# =============================================================================
# DEVICES (printer targets)
# =============================================================================

# Caps físicos default: valores da K2 (600/800/20000). Aplicados quando um
# device não declara explicitamente `limits` ou algum dos campos dentro dele.
# Documentado em .kiro/steering/filamentdb-rules.md.
DEVICE_DEFAULT_LIMITS = {
    "max_extrusion_speed": 600,
    "max_travel_speed": 800,
    "max_acceleration": 20000,
}
DEVICE_DEFAULT_NAME_TEMPLATE = "{layer}mm {type} @{display_name} {nozzle} nozzle - {material}"

_DEVICE_CACHE = {}


def load_device(device_id):
    """Carrega e valida a definição de um device de process-base/devices/<id>.json.

    Valida o schema mínimo (id, display_name) e preenche defaults documentados
    (caps da K2 quando ausentes, name_template canônico, nozzle 0.4). Falha com
    erro explícito citando o id quando o arquivo não existe ou está malformado.
    """
    if device_id in _DEVICE_CACHE:
        return _DEVICE_CACHE[device_id]

    path = DEVICES_DIR / f"{device_id}.json"
    if not path.exists():
        error(f"Device '{device_id}' não encontrado: esperado arquivo em {path}. "
              f"Verifique a referência em combinations.json e crie o JSON do device.")
    try:
        device = load_json(path)
    except (json.JSONDecodeError, OSError) as exc:
        error(f"Device '{device_id}' em {path} está malformado: {exc}")

    # Schema mínimo obrigatório.
    for field in ("id", "display_name"):
        if not device.get(field):
            error(f"Device '{device_id}' ({path}) sem campo obrigatório '{field}'.")
    if device["id"] != device_id:
        error(f"Device em {path} tem id '{device['id']}' != nome do arquivo '{device_id}'.")

    # Defaults documentados.
    device.setdefault("nozzle", "0.4")
    device.setdefault("orca_name_suffix", device_id.upper())
    device.setdefault("name_template", DEVICE_DEFAULT_NAME_TEMPLATE)

    limits = {**DEVICE_DEFAULT_LIMITS, **(device.get("limits") or {})}
    device["limits"] = limits

    device.setdefault("slicers", {})
    device["slicers"].setdefault("orca", {"enabled": False})
    device["slicers"].setdefault("creality_print", {"enabled": False})

    _DEVICE_CACHE[device_id] = device
    return device


def resolve_inherits(inherits_by_layer, layer_height, display_name=None, profile_type=None):
    """Resolve o `inherits` para um layer height a partir da lista por device.

    Percorre `process_inherits_by_layer` (lista de {max, inherits}) e escolhe a
    primeira entrada cujo `max` >= layer_height. Suporta placeholders no valor
    de `inherits` ({layer}, {type}) para templates como o do Creality Print.
    """
    lh = float(layer_height) if layer_height is not None else 0.2
    chosen = None
    for entry in inherits_by_layer:
        if lh <= float(entry["max"]):
            chosen = entry["inherits"]
            break
    if chosen is None and inherits_by_layer:
        chosen = inherits_by_layer[-1]["inherits"]
    if chosen is None:
        return None
    layer_str = f"{float(layer_height):.2f}".rstrip("0").rstrip(".") if layer_height is not None else ""
    # Preserva o formato original do layer height (ex. "0.20") quando string.
    layer_fmt = str(layer_height) if layer_height is not None else ""
    return chosen.format(
        layer=layer_fmt,
        type=(profile_type_display(profile_type) if profile_type else ""),
        display_name=(display_name or ""),
    )


def load_devices_for_combinations(combinations):
    """Carrega todos os devices referenciados em combinations.json.

    Valida que todo id citado em qualquer `devices` (ou em `default_devices`)
    tem arquivo correspondente; falha com erro explícito citando o id ausente.
    Retorna o default_devices resolvido.
    """
    default_devices = combinations.get("default_devices", ["k2"])
    referenced = set(default_devices)
    for combo in combinations["combinations"]:
        for dev_id in combo.get("devices", []):
            referenced.add(dev_id)
    # load_device já falha explicitamente se o arquivo não existir.
    for dev_id in sorted(referenced):
        load_device(dev_id)
    return default_devices


def generate_process_profile(profile_type, layer_height, material_name, device):
    """Gera um perfil de processo combinando base + layer_height + profile_type + material.

    As velocidades sÃ£o definidas com base nas capacidades da impressora (device) e do
    profile_type. O limite volumÃ©trico real Ã© aplicado pelo slicer em runtime,
    baseado no filament_max_volumetric_speed do perfil de filamento selecionado.
    """
    base = load_json(PROCESS_BASE_DIR / "base.json")
    layer_data = load_json(PROCESS_BASE_DIR / "layer_heights" / f"{layer_height}.json")
    type_data = load_json(PROCESS_BASE_DIR / "profile_types" / f"{profile_type}.json")
    material_data = load_json(PROCESS_BASE_DIR / "materials" / f"{material_name}.json")

    # Merge: base < layer_height < profile_type
    profile = {**base, **layer_data, **type_data}

    # Overrides de PROCESSO específicos do material (aplicados APÓS o profile_type).
    # Permite que um material ajuste campos estruturais/de acabamento que, por
    # padrão, viriam do profile_type compartilhado — ex.: PETG com ironing mais
    # leve e ZAA desligado (ajustes conservadores onde o comportamento do PLA
    # não transfere). NÃO são velocidades (essas vêm do bloco de material abaixo);
    # são chaves de processo como ironing_flow, zaa_enabled, etc.
    # Fonte: materials/<material>.json -> "process_overrides": { ... }.
    # Só se aplicam quando o profile_type realmente usa o recurso (ex.: ironing_*
    # só tem efeito se ironing_type != "no ironing", garantido pelo type_data).
    material_overrides = material_data.get("process_overrides", {})
    for ov_key, ov_val in material_overrides.items():
        # Só sobrescreve se o campo já existe no perfil (o recurso está ativo
        # para este profile_type). Evita injetar ironing/ZAA em types que não os
        # têm (ex.: Standard não ganha ZAA só porque o material define override).
        if ov_key in profile:
            profile[ov_key] = ov_val

    # Layer height overrides for adhesion-critical fields (brim, initial_layer_print_height)
    # take precedence over profile_type â thinner layers need more adhesion help regardless
    # of profile_type settings.
    ADHESION_OVERRIDE_FIELDS = {"brim_width", "brim_object_gap", "initial_layer_print_height"}
    for field in ADHESION_OVERRIDE_FIELDS:
        if field in layer_data:
            # Only override if layer_height value provides better adhesion (wider brim, thicker first layer)
            layer_val = float(layer_data[field])
            profile_val = float(profile.get(field, 0))
            if field == "brim_object_gap":
                # Smaller gap = better adhesion, so layer overrides if smaller
                if layer_val < profile_val:
                    profile[field] = layer_data[field]
            else:
                # Larger value = better adhesion (wider brim, thicker first layer)
                if layer_val > profile_val:
                    profile[field] = layer_data[field]

    # Caps físicos derivados do device (não mais hardcoded). O MVS continua
    # responsabilidade exclusiva do perfil de filamento — nenhum cap volumétrico
    # entra no processo.
    limits = device["limits"]
    extrusion_cap = float(limits["max_extrusion_speed"])
    travel_cap = float(limits["max_travel_speed"])
    accel_cap = float(limits["max_acceleration"])

    # Apply material speeds with profile_type multipliers
    mult = PROFILE_MULTIPLIERS.get(profile_type, {"speed": 1.0, "accel": 1.0})
    material_mult = material_data.get("speed_multiplier", 1.0)
    material_accel_mult = material_data.get("acceleration_multiplier", 1.0)

    # Redução de velocidade por altura de camada (combate sub-extrusão em layer
    # heights > 0.20). Justificado pela altura de camada (fluxo volumétrico por mm
    # cresce com a camada), NUNCA pelo MVS do material (MVS é exclusivo do
    # filamento). Aplicado a todos os SPEED_FIELDS exceto travel_speed (movimento
    # sem extrusão). O MVS continua sendo o limitador superior em runtime.
    layer_speed_scale = float(layer_data.get("speed_scale", 1.0))

    for field in SPEED_FIELDS:
        if field in material_data:
            # Multiplicador por campo tem prioridade; depois quality_speed para
            # campos que afetam qualidade visível; senão o speed regular.
            if field in mult.get("field_multipliers", {}):
                speed_mult = mult["field_multipliers"][field]
            elif field in QUALITY_SPEED_FIELDS and "quality_speed" in mult:
                speed_mult = mult["quality_speed"]
            else:
                speed_mult = mult["speed"]
            raw_speed = float(material_data[field]) * speed_mult * material_mult
            # Redução por altura de camada (não toca travel — movimento sem extrusão).
            if field != "travel_speed":
                raw_speed *= layer_speed_scale
            # Cap at machine maximum (vem do device: travel vs extrusão)
            if field == "travel_speed":
                raw_speed = min(raw_speed, travel_cap)
            else:
                raw_speed = min(raw_speed, extrusion_cap)
            # Layer height can define a speed cap (e.g. lower initial_layer_speed
            # for thin layers to improve bed adhesion)
            if field in layer_data:
                layer_cap = float(layer_data[field])
                raw_speed = min(raw_speed, layer_cap)
            profile[field] = str(raw_speed)

    for field in ACCEL_FIELDS:
        if field in material_data:
            raw_accel = float(material_data[field]) * mult["accel"] * material_accel_mult
            # Cap acceleration at machine maximum (vem do device)
            profile[field] = str(min(raw_accel, accel_cap))

    profile["name"] = device["name_template"].format(
        layer=layer_height,
        type=profile_type_display(profile_type),
        display_name=device["display_name"],
        nozzle=device["nozzle"],
        material=material_name,
    )
    profile["print_settings_id"] = profile["name"]

    # inherits do Creality Print: resolvido pela cadeia do device por layer
    # height. Quando o device não tem Creality Print habilitado, o campo fica
    # None (o export CP é pulado para esse device).
    cp_cfg = device["slicers"].get("creality_print", {})
    cp_chain = cp_cfg.get("process_inherits_by_layer")
    if cp_cfg.get("enabled") and cp_chain:
        profile["inherits"] = resolve_inherits(
            cp_chain, layer_height,
            display_name=device["display_name"], profile_type=profile_type,
        )
    else:
        profile["inherits"] = None

    return profile


def coerce_value(column, raw):
    if raw is None or raw == "":
        return None
    if column in BOOL_COLUMNS:
        return int(str(raw).strip().lower() in {"1", "true", "yes"})
    if column in INT_COLUMNS:
        return int(float(raw))
    if column in FLOAT_COLUMNS:
        return float(raw)
    return str(raw)


def seed_processes(validate_profiles: bool = True):
    """Gera perfis de processo via heranÃ§a e insere no banco.

    Se ``validate_profiles`` (default True), roda o validador de invariantes
    (validate.py) sobre os perfis gerados EM MEMÓRIA antes de concluir. O
    validador é read-only: severidade "high" aborta o build (sys.exit via
    error()); "medium"/"low" apenas avisam.
    """
    info("Gerando perfis de processo via heranÃ§a...")

    combinations = load_json(PROCESS_BASE_DIR / "combinations.json")

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    # Garantir que os materiais de processo existam. Materiais como PLA-CF/PETG-CF
    # sÃ³ aparecem em perfis de processo (nÃ£o tÃªm filamento prÃ³prio), entÃ£o podem
    # nÃ£o ter sido criados no seed_filaments. Usamos as MESMAS propriedades
    # canÃ´nicas (material-data/materials.yaml) para nÃ£o recair em defaults 50/50.
    material_defs = load_material_defs()
    process_materials = ["PLA", "PETG", "TPU", "ABS", "PLA-CF", "PETG-CF", "PLA-LW", "PETG-LW"]
    for name in process_materials:
        cur.execute("SELECT id FROM materials WHERE name = ?", (name,))
        if cur.fetchone():
            continue
        m = material_defs.get(name, {})
        cur.execute("""
            INSERT INTO materials(name, description, average_cost, difficulty, strength,
                flexibility, temperature_resistance, uv_resistance, food_safe,
                indoor, outdoor, abrasive, requires_enclosure,
                recommended_nozzle_temp, recommended_bed_temp, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            name,
            m.get("description", ""),
            m.get("average_cost", 50),
            max(0, min(100, 100 - m.get("confidence_base", 50))),
            m.get("strength", 50),
            m.get("flexibility", 50),
            m.get("temp_resist", 50),
            m.get("uv_resist", 50),
            m.get("food_safe", 0),
            m.get("indoor", 1),
            m.get("outdoor", 0),
            m.get("abrasive", 0),
            m.get("requires_enclosure", 0),
            m.get("recommended_nozzle_temp", 220),
            m.get("recommended_bed_temp", 60),
            (m.get("notes") or "").strip(),
        ))

    conn.commit()

    columns = [
        "material_id", "device_id", "profile_name", "profile_type", "layer_height", "initial_layer_height",
        "inner_wall_speed", "outer_wall_speed", "sparse_infill_speed", "internal_solid_infill_speed",
        "top_surface_speed", "initial_layer_speed", "travel_speed", "support_speed", "gap_infill_speed",
        "default_acceleration", "inner_wall_acceleration", "outer_wall_acceleration", "top_surface_acceleration",
        "wall_loops", "wall_generator", "wall_sequence", "sparse_infill_density", "sparse_infill_pattern",
        "internal_solid_infill_pattern", "infill_combination", "top_surface_pattern", "bottom_surface_pattern",
        "top_shell_layers", "bottom_shell_layers", "top_shell_thickness", "bottom_shell_thickness",
        "enable_support", "support_type", "support_on_build_plate_only", "support_top_z_distance",
        "support_interface_spacing", "support_interface_top_layers", "support_object_xy_distance",
        "support_xy_overrides_z", "support_critical_regions_only",
        "brim_width", "brim_object_gap", "ironing_type", "ironing_speed",
        "ironing_flow", "ironing_spacing", "ironing_pattern", "ironing_angle",
        "seam_position",
        "seam_gap", "seam_slope_type", "seam_slope_conditional", "seam_slope_entire_loop",
        "seam_slope_inner_walls", "seam_slope_min_length", "seam_slope_start_height", "seam_slope_steps",
        "staggered_inner_seams", "role_based_wipe_speed", "wipe_on_loops",
        "enable_prime_tower", "prime_tower_width", "prime_tower_brim_width", "prime_volume",
        "flush_into_infill", "flush_into_objects", "flush_into_support", "flush_multiplier",
        "single_extruder_multi_material_priming", "wiping_volumes_extruders",
        "wipe_tower_bridging", "wipe_tower_cone_angle", "wipe_tower_extra_spacing",
        "wipe_tower_no_sparse_layers", "wipe_tower_rotation_angle",
        "prime_tower_enhance_type", "ooze_prevention",
        "zaa_enabled", "zaa_minimize_perimeter_height", "zaa_min_z",
        "printer_model", "nozzle_size", "base_id", "inherits", "version",
        "description", "notes", "active",
    ]

    # JSON field name -> DB column name mapping
    json_to_col = {"initial_layer_print_height": "initial_layer_height"}

    default_devices = load_devices_for_combinations(combinations)

    # Acumula os perfis gerados em memória (+ metadados de origem) para o
    # validador de invariantes rodar antes de concluir. Read-only: nada aqui
    # altera DB nem perfis.
    generated = []
    loaded_devices = {}

    inserted = 0
    for combo in combinations["combinations"]:
        profile_type = combo["profile_type"]
        combo_devices = combo.get("devices", default_devices)
        for device_id in combo_devices:
            device = load_device(device_id)
            loaded_devices[device_id] = device
            for layer_height in combo["layer_heights"]:
                for material in combo["materials"]:
                    profile_data = generate_process_profile(profile_type, layer_height, material, device)

                    if validate_profiles:
                        import validate  # import tardio: quebra o ciclo build<->validate
                        generated.append(validate.GeneratedProfile(
                            profile=profile_data,
                            profile_type=profile_type,
                            layer_height=layer_height,
                            material=material,
                            device=device,
                        ))

                    cur.execute("SELECT id FROM materials WHERE name = ?", (material,))
                    material_row = cur.fetchone()
                    if not material_row:
                        warn(f"Material {material} nao encontrado, pulando")
                        continue

                    row = {
                        "material_id": material_row[0],
                        "device_id": device_id,
                        "profile_name": profile_data["name"],
                        "profile_type": profile_type,
                        "layer_height": float(layer_height),
                        "printer_model": "Creality K2 Combo",
                        "nozzle_size": 0.4,
                        "base_id": profile_data.get("base_id", "GP004"),
                        "inherits": profile_data.get("inherits"),
                        "version": profile_data.get("version", "26.4.28.18"),
                        "description": f"Perfil {profile_type} para {material} - {device['display_name']} 0.4mm",
                        "notes": f"Gerado via heranca: {device_id}/{profile_type}/{layer_height}/{material}",
                        "active": 1,
                    }

                    # Map all other fields
                    for json_key, value in profile_data.items():
                        col = json_to_col.get(json_key, json_key)
                        if col in row:
                            continue
                        if col in set(columns):
                            coerced = coerce_value(col, value)
                            if coerced is not None:
                                row[col] = coerced

                    values = [row.get(col) for col in columns]
                    placeholders = ", ".join(["?"] * len(columns))
                    cur.execute(
                        f"INSERT INTO process_profiles({', '.join(columns)}) VALUES ({placeholders})",
                        values,
                    )
                    inserted += 1

    conn.commit()
    conn.close()
    info(f"Perfis de processo gerados: {inserted}")

    if validate_profiles:
        import validate  # import tardio: build já está em sys.modules aqui
        info("Validando invariantes dos perfis de processo...")
        violations = validate.run_all(generated, loaded_devices, combinations)
        highs = [v for v in violations if v.severity == "high"]
        lows = [v for v in violations if v.severity != "high"]
        for v in lows:
            warn(str(v))
        if highs:
            for v in highs:
                error_msg = str(v)
                print(f"\033[0;31m[ERROR]\033[0m {error_msg}", file=sys.stderr)
            error(
                f"Validação de invariantes falhou: {len(highs)} violação(ões) de "
                f"severidade ALTA (ver acima). Build abortado."
            )
        info(
            f"Validação concluída: {len(violations)} aviso(s), 0 violação(ões) ALTA."
        )


# =============================================================================
# STEP 4: EXPORT FILAMENTS (Creality Print format)
# =============================================================================

NOZZLE_BASE = "Hyper PLA @Creality K2 0.4 nozzle"

# Curadoria de exportação para os slicers.
#
# A exportação NÃO é mais por fabricante. Cada perfil de filamento decide se é
# exportado via a flag `export: true` no YAML (coluna `export_enabled` no banco).
# Isso mantém a fonte de verdade junto do produto e evita listas paralelas.
#
# Override por variável de ambiente `EXPORT_OVERRIDE`:
#   __ALL__  -> exporta todos os perfis ativos (ignora a flag)
#   vazio    -> comportamento padrão: só perfis com export_enabled = 1
_export_override = os.environ.get("EXPORT_OVERRIDE", "")
EXPORT_ALL = _export_override == "__ALL__"


def _export_allowed(export_enabled):
    """Decide se um perfil deve ser exportado para os slicers.

    Regra: exporta se a flag `export_enabled` estiver ligada no catálogo,
    ou se o override `EXPORT_OVERRIDE=__ALL__` estiver ativo.
    """
    return EXPORT_ALL or bool(export_enabled)


def write_info_stable(info_path, sync_info, base_id):
    """Escreve o .info do Creality Print preservando setting_id/updated_time
    quando o conteúdo ESTÁVEL (sync_info, user_id, base_id) não mudou.

    O Creality Print usa setting_id/updated_time só como carimbo; regenerá-los a
    cada build (com time.time()) poluía o diff do git com churn de timestamp em
    TODO .info a cada publish, mesmo sem mudança real. Aqui o timestamp só muda
    quando algo estável muda — mantendo os .info versionados (proposital, ver
    .gitignore) com diffs limpos.
    """
    user_id = "8401264742"
    stable_now = f"sync_info = {sync_info}\nuser_id = {user_id}\nbase_id = {base_id}\n"

    reuse_ts = None
    if info_path.exists():
        try:
            existing = info_path.read_text(encoding="utf-8")
            lines = dict(
                l.split(" = ", 1) for l in existing.splitlines() if " = " in l
            )
            # Reconstrói o conteúdo estável do arquivo existente para comparar.
            existing_stable = (
                f"sync_info = {lines.get('sync_info','')}\n"
                f"user_id = {lines.get('user_id','')}\n"
                f"base_id = {lines.get('base_id','')}\n"
            )
            if existing_stable == stable_now and "updated_time" in lines:
                reuse_ts = lines["updated_time"].strip()
        except Exception:
            reuse_ts = None

    ts = reuse_ts if reuse_ts is not None else str(int(time.time()))
    with open(info_path, "w", encoding="utf-8") as f:
        f.write(
            f"sync_info = {sync_info}\nuser_id = {user_id}\n"
            f"setting_id = {ts}\nbase_id = {base_id}\nupdated_time = {ts}\n"
        )


def export_filaments():
    """Exporta perfis de filamento do banco para Creality-Print/filaments/."""
    info("Exportando filamentos para Creality-Print/filaments/...")

    # Limpa diretÃ³rio para evitar arquivos Ã³rfÃ£os de builds anteriores
    # NOTA: remove apenas .json; .info sao PRESERVADOS para write_info_stable
    # reusar o timestamp quando o conteudo nao muda (evita churn no git).
    if EXPORT_FILAMENTS_DIR.exists():
        for f in EXPORT_FILAMENTS_DIR.iterdir():
            if f.suffix == ".json":
                f.unlink()
    EXPORT_FILAMENTS_DIR.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("""
        SELECT
            mf.name as brand, m.name as material, fp.profile_name,
            fp.nozzle_temp_initial, fp.nozzle_temp_min, fp.nozzle_temp_max,
            fp.bed_temp, fp.flow_ratio, fp.max_volumetric_speed, fp.inherits,
            fp.export_enabled
        FROM filament_profiles fp
        JOIN manufacturers mf ON mf.id = fp.manufacturer_id
        JOIN materials m ON m.id = fp.material_id
        WHERE fp.active = 1
    """)
    rows = cur.fetchall()
    conn.close()

    exported = 0
    for row in rows:
        brand, material, profile_name, n_init, n_min, n_max, bed, flow, mvs, inherits, export_enabled = row

        # Curadoria por produto: só exporta perfis marcados com export: true no YAML
        # (ou tudo, se EXPORT_OVERRIDE=__ALL__).
        if not _export_allowed(export_enabled):
            continue

        payload = {
            "base_id": "GFSA04",
            "filament_flow_ratio": [str(flow)],
            "filament_max_volumetric_speed": [str(mvs)],
            "filament_settings_id": [profile_name],
            "filament_vendor": [brand],
            "filament_type": [material],
            "filament_density": ["1.24"],
            "filament_diameter": ["1.75"],
            "from": "User",
            "hot_plate_temp": [str(bed)],
            "hot_plate_temp_initial_layer": [str(int(bed) + 5)],
            "inherits": inherits or NOZZLE_BASE,
            "is_custom_defined": "0",
            "name": profile_name,
            "nozzle_temperature": [str(n_init)],
            "nozzle_temperature_initial_layer": [str(n_init)],
            "nozzle_temperature_range_low": [str(n_min)],
            "nozzle_temperature_range_high": [str(n_max)],
            "textured_plate_temp": [str(bed)],
            "textured_plate_temp_initial_layer": [str(int(bed) + 5)],
            "version": "26.4.28.18",
        }

        file_base = profile_name
        json_path = EXPORT_FILAMENTS_DIR / f"{file_base}.json"
        info_path = EXPORT_FILAMENTS_DIR / f"{file_base}.info"

        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=4)

        write_info_stable(info_path, sync_info="update", base_id="GFSA04")

        exported += 1

    filter_desc = "todos (override)" if EXPORT_ALL else "export: true"
    info(f"Exportados: {exported} perfis de filamento (de {len(rows)} no banco, filtro: {filter_desc})")


# =============================================================================
# STEP 5: EXPORT PROCESSES (Creality Print format)
# =============================================================================

def export_processes():
    """Exporta perfis de processo do banco para Creality-Print/process/."""
    info("Exportando processos para Creality-Print/process/...")

    # Limpa diretÃ³rio para evitar arquivos Ã³rfÃ£os de builds anteriores
    # NOTA: remove apenas .json; .info sao PRESERVADOS para write_info_stable
    # reusar o timestamp quando o conteudo nao muda (evita churn no git).
    if EXPORT_PROCESS_DIR.exists():
        for f in EXPORT_PROCESS_DIR.iterdir():
            if f.suffix == ".json":
                f.unlink()
    EXPORT_PROCESS_DIR.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("""
        SELECT
            pp.profile_name, pp.profile_type, pp.layer_height, pp.initial_layer_height,
            pp.inner_wall_speed, pp.outer_wall_speed, pp.sparse_infill_speed,
            pp.internal_solid_infill_speed, pp.top_surface_speed, pp.initial_layer_speed,
            pp.travel_speed, pp.support_speed, pp.gap_infill_speed,
            pp.default_acceleration, pp.inner_wall_acceleration,
            pp.outer_wall_acceleration, pp.top_surface_acceleration,
            pp.wall_loops, pp.wall_generator, pp.wall_sequence,
            pp.sparse_infill_density, pp.sparse_infill_pattern,
            pp.internal_solid_infill_pattern, pp.infill_combination,
            pp.top_surface_pattern, pp.bottom_surface_pattern,
            pp.top_shell_layers, pp.bottom_shell_layers,
            pp.top_shell_thickness, pp.bottom_shell_thickness,
            pp.enable_support, pp.support_type, pp.support_on_build_plate_only,
            pp.support_top_z_distance, pp.support_interface_spacing,
            pp.support_interface_top_layers, pp.support_object_xy_distance,
            pp.support_xy_overrides_z, pp.support_critical_regions_only,
            pp.brim_width, pp.brim_object_gap,
            pp.ironing_type, pp.ironing_speed, pp.ironing_flow, pp.ironing_spacing,
            pp.seam_position, pp.seam_gap, pp.seam_slope_type,
            pp.seam_slope_conditional, pp.seam_slope_entire_loop,
            pp.seam_slope_inner_walls, pp.seam_slope_min_length,
            pp.seam_slope_start_height, pp.seam_slope_steps,
            pp.staggered_inner_seams, pp.role_based_wipe_speed, pp.wipe_on_loops,
            pp.enable_prime_tower, pp.prime_tower_width, pp.prime_tower_brim_width,
            pp.prime_volume,
            pp.flush_into_infill, pp.flush_into_objects, pp.flush_into_support,
            pp.flush_multiplier,
            pp.single_extruder_multi_material_priming, pp.wiping_volumes_extruders,
            pp.wipe_tower_bridging, pp.wipe_tower_cone_angle, pp.wipe_tower_extra_spacing,
            pp.wipe_tower_no_sparse_layers, pp.wipe_tower_rotation_angle,
            pp.prime_tower_enhance_type, pp.ooze_prevention,
            pp.printer_model, pp.base_id, pp.inherits, pp.version,
            m.name AS material_name, pp.device_id,
            pp.zaa_enabled, pp.zaa_minimize_perimeter_height, pp.zaa_min_z,
            pp.ironing_pattern, pp.ironing_angle
        FROM process_profiles pp
        JOIN materials m ON m.id = pp.material_id
        WHERE pp.active = 1
    """)
    rows = cur.fetchall()
    conn.close()

    exported = 0
    for row in rows:
        profile_name = row[0]
        device_id = row[79]

        # Creality Print só gera para devices que o suportam (CC2 é Orca-only).
        device = load_device(device_id)
        if not device["slicers"].get("creality_print", {}).get("enabled"):
            continue

        data = {
            "type": "process",
            "base_id": row[75] if row[75] else "GP004",
            "from": "User",
            "instantiation": "true",
            "inherits": row[76] if row[76] else "0.20mm Standard @Creality K2 0.4 nozzle",
            "is_custom_defined": "0",
            "name": profile_name,
            "print_settings_id": profile_name,
            "version": row[77] if row[77] else "26.4.28.18",
        }

        # Map indexed fields
        field_map = [
            (2, "layer_height"),
            (3, "initial_layer_print_height"), (4, "inner_wall_speed"),
            (5, "outer_wall_speed"), (6, "sparse_infill_speed"),
            (7, "internal_solid_infill_speed"), (8, "top_surface_speed"),
            (9, "initial_layer_speed"), (10, "travel_speed"),
            (11, "support_speed"), (12, "gap_infill_speed"),
            (13, "default_acceleration"), (14, "inner_wall_acceleration"),
            (15, "outer_wall_acceleration"), (16, "top_surface_acceleration"),
            (17, "wall_loops"), (18, "wall_generator"), (19, "wall_sequence"),
            (20, "sparse_infill_density"), (21, "sparse_infill_pattern"),
            (22, "internal_solid_infill_pattern"), (23, "infill_combination"),
            (24, "top_surface_pattern"), (25, "bottom_surface_pattern"),
            (26, "top_shell_layers"), (27, "bottom_shell_layers"),
            (28, "top_shell_thickness"), (29, "bottom_shell_thickness"),
            (30, "enable_support"), (31, "support_type"),
            (32, "support_on_build_plate_only"), (33, "support_top_z_distance"),
            (34, "support_interface_spacing"), (35, "support_interface_top_layers"),
            (36, "support_object_xy_distance"), (37, "support_xy_overrides_z"),
            (38, "support_critical_regions_only"),
            (39, "brim_width"), (40, "brim_object_gap"),
            (41, "ironing_type"), (42, "ironing_speed"),
            (43, "ironing_flow"), (44, "ironing_spacing"),
            (45, "seam_position"), (46, "seam_gap"), (47, "seam_slope_type"),
            (48, "seam_slope_conditional"), (49, "seam_slope_entire_loop"),
            (50, "seam_slope_inner_walls"), (51, "seam_slope_min_length"),
            (52, "seam_slope_start_height"), (53, "seam_slope_steps"),
            (54, "staggered_inner_seams"), (55, "role_based_wipe_speed"),
            (56, "wipe_on_loops"),
            (57, "enable_prime_tower"), (58, "prime_tower_width"),
            (59, "prime_tower_brim_width"), (60, "prime_volume"),
            (61, "flush_into_infill"), (62, "flush_into_objects"),
            (63, "flush_into_support"),
            # flush_multiplier (idx 64) NÃO é emitido no processo do Creality
            # Print: o CP rejeita essa chave em presets de processo ("incorrect
            # keys: flush_multiplier, which were removed") e INVALIDA o preset
            # inteiro, fazendo nenhum processo aparecer na UI. É chave de
            # filamento/gerenciada pelo slicer, não de processo no CP.
            (65, "single_extruder_multi_material_priming"),
            (66, "wiping_volumes_extruders"), (67, "wipe_tower_bridging"),
            (68, "wipe_tower_cone_angle"), (69, "wipe_tower_extra_spacing"),
            (70, "wipe_tower_no_sparse_layers"), (71, "wipe_tower_rotation_angle"),
            (72, "prime_tower_enhance_type"), (73, "ooze_prevention"),
        ]

        for idx, key in field_map:
            if row[idx] is not None:
                val = row[idx]
                # Round speed/float values for clean output
                if isinstance(val, float):
                    # Round to 1 decimal for speeds, 2 for small values
                    if val > 10:
                        val = round(val, 1)
                    else:
                        val = round(val, 2)
                data[key] = str(val)

        # ZAA (Z-layer anti-aliasing / Z contouring): só emitir quando ligado
        # (Detail). Espelha o tratamento condicional do ironing — demais profile
        # types não declaram zaa_* e ficam sem as chaves.
        if row[80] and str(row[80]).strip() not in {"", "0"}:
            data["zaa_enabled"] = str(row[80])
            if row[81] is not None:
                # O Creality Print nomeia este campo "zaa_wall_lowering_min_slope"
                # (verificado gravando 55 na UI e lendo o preset salvo), NÃO
                # "zaa_minimize_perimeter_height" (nome do lineage OrcaSlicer).
                # Com o nome errado o CP ignora o valor e mostra o default 0.
                # O Orca usa o nome original (ver export_orca_processes).
                data["zaa_wall_lowering_min_slope"] = str(row[81])
            if row[82] is not None:
                data["zaa_min_z"] = str(row[82])

        # Ironing pattern/angle: só quando há ironing ativo (espelha o guard do
        # ironing — types sem ironing não carregam pattern/angle órfãos).
        # ironing_type = row[41].
        if row[41] and str(row[41]).strip() != "no ironing":
            if row[83] is not None:
                data["ironing_pattern"] = str(row[83])
            if row[84] is not None:
                data["ironing_angle"] = str(row[84])

        file_base = profile_name
        json_path = EXPORT_PROCESS_DIR / f"{file_base}.json"
        info_path = EXPORT_PROCESS_DIR / f"{file_base}.info"

        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=4, ensure_ascii=False)

        write_info_stable(info_path, sync_info="", base_id=data.get("base_id", "GP004"))

        exported += 1

    info(f"Exportados: {exported} perfis de processo")


# =============================================================================
# STEP 6: EXPORT FILAMENTS (Orca Slicer format)
# =============================================================================

# Mapping material -> Orca base filament profile to inherit from
ORCA_FILAMENT_INHERITS = {
    "PLA": "fdm_filament_pla",
    "PETG": "fdm_filament_petg",
    "ABS": "fdm_filament_abs",
    "ASA": "fdm_filament_asa",
    "TPU": "fdm_filament_tpu",
    "PLA-CF": "fdm_filament_pla",
    "PETG-CF": "fdm_filament_petg",
    "PLA-LW": "fdm_filament_pla",
    "PETG-LW": "fdm_filament_petg",
    "SUPPORT": "fdm_filament_pla",
}

# Mapping material -> filament_type field for Orca
ORCA_FILAMENT_TYPE = {
    "PLA": "PLA",
    "PETG": "PETG",
    "ABS": "ABS",
    "ASA": "ASA",
    "TPU": "TPU",
    "PLA-CF": "PLA-CF",
    "PETG-CF": "PETG-CF",
    "PLA-LW": "PLA",
    "PETG-LW": "PETG",
    "SUPPORT": "Support",
}


def orca_enabled_devices():
    """Lista (ordenada) de devices com Orca habilitado, derivada de combinations.

    O filamento descreve o material (não a máquina), então é exportado uma vez
    por device Orca habilitado — cada um com seu sufixo e compatible_printers.
    """
    combinations = load_json(PROCESS_BASE_DIR / "combinations.json")
    referenced = set(combinations.get("default_devices", ["k2"]))
    for combo in combinations["combinations"]:
        referenced.update(combo.get("devices", []))
    result = []
    for dev_id in sorted(referenced):
        device = load_device(dev_id)
        if device["slicers"].get("orca", {}).get("enabled"):
            result.append(device)
    return result


def export_orca_filaments():
    """Exporta perfis de filamento do banco para OrcaSlicer/filament/."""
    info("Exportando filamentos para OrcaSlicer/filament/...")

    _clean_export_tree(EXPORT_ORCA_FILAMENTS_DIR)
    EXPORT_ORCA_FILAMENTS_DIR.mkdir(parents=True, exist_ok=True)

    devices = orca_enabled_devices()

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("""
        SELECT
            mf.name as brand, m.name as material, fp.profile_name,
            fp.nozzle_temp_initial, fp.nozzle_temp_min, fp.nozzle_temp_max,
            fp.bed_temp, fp.flow_ratio, fp.max_volumetric_speed,
            fp.export_enabled
        FROM filament_profiles fp
        JOIN manufacturers mf ON mf.id = fp.manufacturer_id
        JOIN materials m ON m.id = fp.material_id
        WHERE fp.active = 1
    """)
    rows = cur.fetchall()
    conn.close()

    exported = 0
    for row in rows:
        brand, material, profile_name, n_init, n_min, n_max, bed, flow, mvs, export_enabled = row

        if not _export_allowed(export_enabled):
            continue

        filament_type = ORCA_FILAMENT_TYPE.get(material, "PLA")
        bed_temp = int(bed) if bed else 60

        # Exporta o mesmo filamento uma vez por device Orca habilitado, cada um
        # com seu sufixo de nome, inherits e compatible_printers.
        for device in devices:
            orca_cfg = device["slicers"]["orca"]
            suffix = device["orca_name_suffix"]
            orca_name = f"{profile_name} @{suffix}"

            # O preset-pai de filamento é POR DEVICE: cada máquina expõe nomes
            # de pai próprios no Orca (K2: "Generic PLA @K2-all"; CC2: "Elegoo
            # PLA @ECC2"). Os genéricos fdm_filament_* NÃO existem na instalação
            # da K2 — herdar deles faz o Orca rejeitar com "can not find parent"
            # e o filamento nunca aparece. Resolve-se via
            # filament_inherits_by_material na definição do device; o mapa
            # genérico ORCA_FILAMENT_INHERITS fica só como fallback para devices
            # que ainda não declararam o seu.
            fil_inherits_map = orca_cfg.get("filament_inherits_by_material", {})
            inherits = fil_inherits_map.get(material)
            if not inherits:
                inherits = ORCA_FILAMENT_INHERITS.get(material, "fdm_filament_pla")

            payload = {
                "type": "filament",
                "name": orca_name,
                "version": ORCA_CONFIG_VERSION,
                "inherits": inherits,
                "from": "User",
                "instantiation": "true",
                "filament_flow_ratio": [str(flow or 1.0)],
                "filament_max_volumetric_speed": [str(int(mvs)) if mvs else "14"],
                "filament_type": [filament_type],
                "filament_vendor": [brand],
                "nozzle_temperature": [str(n_init)],
                "nozzle_temperature_initial_layer": [str(n_init)],
                "nozzle_temperature_range_low": [str(n_min)],
                "nozzle_temperature_range_high": [str(n_max)],
                "hot_plate_temp": [str(bed_temp)],
                "hot_plate_temp_initial_layer": [str(bed_temp + 5)],
                "textured_plate_temp": [str(bed_temp)],
                "textured_plate_temp_initial_layer": [str(bed_temp + 5)],
                "cool_plate_temp": [str(bed_temp)],
                "cool_plate_temp_initial_layer": [str(bed_temp + 5)],
                "compatible_printers": list(orca_cfg.get("compatible_printers", [])),
            }

            out_dir = orca_filament_dir_for_device(device["id"])
            out_dir.mkdir(parents=True, exist_ok=True)
            json_path = out_dir / f"{orca_name}.json"
            with open(json_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=4, ensure_ascii=False)
            exported += 1

    filter_desc = "todos (override)" if EXPORT_ALL else "export: true"
    info(f"Exportados: {exported} perfis de filamento Orca (filtro: {filter_desc})")


# =============================================================================
# STEP 7: EXPORT PROCESSES (Orca Slicer format)
# =============================================================================

# Versão do formato de config do OrcaSlicer. Distinta da versão do Creality
# Print (26.4.28.18, formato próprio do CP). O Orca REJEITA presets de usuário
# sem este campo com "invalid version in config" e não os lista na UI — logo é
# obrigatório em todo payload Orca (filamento e processo). Valor confirmado nos
# presets que o próprio Orca 2.5.0 grava no diretório de usuário (2.3.2.75); o
# Orca faz upgrade de versão de config pra frente sem problema.
ORCA_CONFIG_VERSION = "2.3.2.75"

# Piso da primeira camada no export Orca (stock Orca/K2 usa 0.20 em todas as alturas).
ORCA_MIN_INITIAL_LAYER_HEIGHT = 0.20

# Orca process profiles inherit from the built-in K2 Standard profile
ORCA_PROCESS_BASE = "0.20mm Standard @Creality K2 0.4 nozzle"

# Device cuja saída Orca permanece na raiz dos diretórios de export (layout
# legado, preserva regressão zero e não quebra o run-orca-slicer.sh existente).
# Devices adicionais vão para subpastas <dir>/<device_id>/.
ORCA_FLAT_DEVICE = "k2"


def _clean_export_tree(root):
    """Remove .json/.info de um diretório de export, incluindo subpastas de device.

    Preserva o diretório raiz. Remove subdiretórios de device vazios após limpar
    para não deixar pastas órfãs de devices que saíram do combinations.json.
    """
    if not root.exists():
        return
    for path in sorted(root.rglob("*"), reverse=True):
        if path.is_file() and path.suffix in (".json", ".info"):
            path.unlink()
        elif path.is_dir():
            try:
                path.rmdir()  # só remove se vazio
            except OSError:
                pass


def orca_process_dir_for_device(device_id):
    """Diretório de export de processos Orca para um device.

    K2 (ORCA_FLAT_DEVICE) usa o diretório raiz legado; demais devices vão para
    uma subpasta por id, isolando a saída e preservando o layout atual.
    """
    if device_id == ORCA_FLAT_DEVICE:
        return EXPORT_ORCA_PROCESS_DIR
    return EXPORT_ORCA_PROCESS_DIR / device_id


def orca_filament_dir_for_device(device_id):
    """Diretório de export de filamentos Orca para um device (ver acima)."""
    if device_id == ORCA_FLAT_DEVICE:
        return EXPORT_ORCA_FILAMENTS_DIR
    return EXPORT_ORCA_FILAMENTS_DIR / device_id


def export_orca_processes():
    """Exporta perfis de processo para OrcaSlicer/process/.

    Os perfis herdam do built-in do Orca e sobrescrevem apenas os campos
    que personalizamos (velocidades, aceleraÃ§Ãµes, estrutura).
    """
    info("Exportando processos para OrcaSlicer/process/...")

    _clean_export_tree(EXPORT_ORCA_PROCESS_DIR)
    EXPORT_ORCA_PROCESS_DIR.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("""
        SELECT
            pp.profile_name, pp.profile_type, pp.layer_height, pp.initial_layer_height,
            pp.inner_wall_speed, pp.outer_wall_speed, pp.sparse_infill_speed,
            pp.internal_solid_infill_speed, pp.top_surface_speed, pp.initial_layer_speed,
            pp.travel_speed, pp.support_speed, pp.gap_infill_speed,
            pp.default_acceleration, pp.inner_wall_acceleration,
            pp.outer_wall_acceleration, pp.top_surface_acceleration,
            pp.wall_loops, pp.wall_sequence,
            pp.sparse_infill_density, pp.sparse_infill_pattern,
            pp.top_shell_layers, pp.bottom_shell_layers,
            pp.seam_position, pp.seam_gap, pp.seam_slope_type,
            pp.seam_slope_conditional, pp.seam_slope_entire_loop,
            pp.seam_slope_inner_walls, pp.seam_slope_min_length,
            pp.seam_slope_start_height, pp.seam_slope_steps,
            pp.staggered_inner_seams,
            pp.ironing_type, pp.ironing_speed, pp.ironing_flow, pp.ironing_spacing,
            pp.support_critical_regions_only,
            pp.single_extruder_multi_material_priming, pp.wiping_volumes_extruders,
            pp.wipe_tower_bridging, pp.wipe_tower_cone_angle, pp.wipe_tower_extra_spacing,
            pp.wipe_tower_no_sparse_layers, pp.wipe_tower_rotation_angle,
            pp.prime_tower_enhance_type, pp.ooze_prevention,
            pp.wall_generator, pp.internal_solid_infill_pattern,
            pp.infill_combination, pp.top_surface_pattern, pp.bottom_surface_pattern,
            pp.top_shell_thickness, pp.bottom_shell_thickness,
            pp.enable_support, pp.support_type, pp.support_on_build_plate_only,
            pp.support_top_z_distance, pp.support_interface_spacing,
            pp.support_interface_top_layers, pp.support_object_xy_distance,
            pp.support_xy_overrides_z, pp.brim_width, pp.brim_object_gap,
            pp.role_based_wipe_speed, pp.wipe_on_loops,
            pp.enable_prime_tower, pp.prime_tower_width, pp.prime_tower_brim_width,
            pp.prime_volume, pp.flush_into_infill, pp.flush_into_objects,
            pp.flush_into_support,
            m.name AS material_name, pp.device_id,
            pp.zaa_enabled, pp.zaa_minimize_perimeter_height, pp.zaa_min_z,
            pp.ironing_pattern, pp.ironing_angle
        FROM process_profiles pp
        JOIN materials m ON m.id = pp.material_id
        WHERE pp.active = 1
    """)
    rows = cur.fetchall()
    conn.close()

    exported = 0
    for row in rows:
        (profile_name, profile_type, layer_height, initial_layer_height,
         inner_wall, outer_wall, sparse_infill, solid_infill, top_surface,
         initial_layer, travel, support, gap_infill,
         default_accel, inner_accel, outer_accel, top_accel,
         wall_loops, wall_sequence, infill_density, infill_pattern,
         top_shell, bottom_shell, seam_position, seam_gap, seam_slope_type,
         seam_slope_conditional, seam_slope_entire_loop,
         seam_slope_inner_walls, seam_slope_min_length,
         seam_slope_start_height, seam_slope_steps,
         staggered_inner_seams,
         ironing_type, ironing_speed, ironing_flow, ironing_spacing,
         support_critical_regions_only,
         single_extruder_multi_material_priming, wiping_volumes_extruders,
         wipe_tower_bridging, wipe_tower_cone_angle, wipe_tower_extra_spacing,
         wipe_tower_no_sparse_layers, wipe_tower_rotation_angle,
         prime_tower_enhance_type, ooze_prevention,
         wall_generator, internal_solid_infill_pattern,
         infill_combination, top_surface_pattern, bottom_surface_pattern,
         top_shell_thickness, bottom_shell_thickness,
         enable_support, support_type, support_on_build_plate_only,
         support_top_z_distance, support_interface_spacing,
         support_interface_top_layers, support_object_xy_distance,
         support_xy_overrides_z, brim_width, brim_object_gap,
         role_based_wipe_speed, wipe_on_loops,
         enable_prime_tower, prime_tower_width, prime_tower_brim_width,
         prime_volume, flush_into_infill, flush_into_objects,
         flush_into_support,
         material_name, device_id,
         zaa_enabled, zaa_minimize_perimeter_height, zaa_min_z,
         ironing_pattern, ironing_angle) = row

        # Resolve device: inherits e compatible_printers vêm da definição.
        device = load_device(device_id)
        orca_cfg = device["slicers"].get("orca", {})
        if not orca_cfg.get("enabled"):
            continue

        # Orca profile name (same as Creality Print)
        orca_name = profile_name

        orca_inherits = resolve_inherits(
            orca_cfg.get("process_inherits_by_layer", []),
            layer_height,
            display_name=device["display_name"],
            profile_type=profile_type,
        )

        # Publicação por device: K2 no diretório atual, demais em subpastas.
        out_dir = orca_process_dir_for_device(device_id)
        out_dir.mkdir(parents=True, exist_ok=True)

        data = {
            "type": "process",
            "name": orca_name,
            "version": ORCA_CONFIG_VERSION,
            "inherits": orca_inherits,
            "from": "User",
            "instantiation": "true",
            "compatible_printers": list(orca_cfg.get("compatible_printers", [])),
        }

        # Only set fields we override (Orca inherits the rest from base)
        def set_val(key, val, as_int=False):
            if val is not None:
                if as_int:
                    data[key] = str(int(float(val)))
                elif isinstance(val, float):
                    data[key] = str(int(val)) if val == int(val) else str(round(val, 1))
                else:
                    data[key] = str(val)

        # Distâncias pequenas: preservar 2 casas (set_val arredonda a 1 casa e
        # colapsaria 0.25→0.2 / 0.15→0.1 / 0.45→0.5 — corrupção silenciosa).
        # Espelha o tratamento já usado para ironing_spacing.
        def set_2dp(key, val):
            if val is not None:
                v = float(val)
                data[key] = str(int(v)) if v == int(v) else str(round(v, 2))

        # layer_height: 2 casas (set_val padrão colapsava 0.12→"0.1" / 0.16→"0.2",
        # fazendo o Orca fatiar na altura errada nesses layer heights finos).
        set_2dp("layer_height", layer_height)
        set_val("inner_wall_speed", inner_wall, as_int=True)
        set_val("outer_wall_speed", outer_wall, as_int=True)
        set_val("sparse_infill_speed", sparse_infill, as_int=True)
        set_val("internal_solid_infill_speed", solid_infill, as_int=True)
        set_val("top_surface_speed", top_surface, as_int=True)
        set_val("initial_layer_speed", initial_layer, as_int=True)
        set_val("travel_speed", travel, as_int=True)
        set_val("support_speed", support, as_int=True)
        set_val("gap_infill_speed", gap_infill, as_int=True)
        set_val("default_acceleration", default_accel, as_int=True)
        set_val("inner_wall_acceleration", inner_accel, as_int=True)
        set_val("outer_wall_acceleration", outer_accel, as_int=True)
        set_val("top_surface_acceleration", top_accel, as_int=True)
        set_val("wall_loops", wall_loops, as_int=True)
        set_val("top_shell_layers", top_shell, as_int=True)
        set_val("bottom_shell_layers", bottom_shell, as_int=True)
        set_val("seam_position", seam_position)
        set_val("seam_gap", seam_gap)
        set_val("seam_slope_type", seam_slope_type)
        set_val("seam_slope_conditional", seam_slope_conditional, as_int=True)
        set_val("seam_slope_entire_loop", seam_slope_entire_loop, as_int=True)
        set_val("seam_slope_inner_walls", seam_slope_inner_walls, as_int=True)
        set_val("seam_slope_min_length", seam_slope_min_length, as_int=True)
        set_val("seam_slope_start_height", seam_slope_start_height, as_int=True)
        set_val("seam_slope_steps", seam_slope_steps, as_int=True)
        set_val("staggered_inner_seams", staggered_inner_seams, as_int=True)

        # Suporte apenas em regiões críticas é padrão obrigatório (materializado
        # explícito em todo JSON — invariante travada por teste).
        set_val("support_critical_regions_only", support_critical_regions_only, as_int=True)

        # Cobertura de campos de perfil: espelha o field_map do export CP
        # (export_processes) para que o Orca emita os mesmos campos de processo.
        # Exclusões propositais: flush_multiplier (rejeitado pelo CP; mantido fora
        # do Orca também), colunas [meta] e zaa_* (tratados em bloco próprio).
        initial_lh = initial_layer_height if initial_layer_height is not None else layer_height
        # Orca-only: primeira camada nunca abaixo de 0.20 (padrão stock do Orca na
        # K2). Camada inicial mais alta melhora a adesão na PEI em alturas finas.
        # O export CP mantém initial == layer_height (invariante do CFS do CP).
        try:
            initial_lh = max(float(initial_lh), ORCA_MIN_INITIAL_LAYER_HEIGHT)
        except (TypeError, ValueError):
            pass
        set_2dp("initial_layer_print_height", initial_lh)

        # Parede
        set_val("wall_generator", wall_generator)
        set_val("wall_sequence", wall_sequence)

        # Padrões de preenchimento/superfície
        set_val("internal_solid_infill_pattern", internal_solid_infill_pattern)
        set_val("infill_combination", infill_combination, as_int=True)
        set_val("top_surface_pattern", top_surface_pattern)
        set_val("bottom_surface_pattern", bottom_surface_pattern)

        # Espessura de casca (2 casas: valores por layer height como 0.84/0.96/1.12)
        set_2dp("top_shell_thickness", top_shell_thickness)
        set_2dp("bottom_shell_thickness", bottom_shell_thickness)

        # Suporte (bloco completo)
        set_val("enable_support", enable_support, as_int=True)
        set_val("support_type", support_type)
        set_val("support_on_build_plate_only", support_on_build_plate_only, as_int=True)
        set_2dp("support_top_z_distance", support_top_z_distance)
        set_2dp("support_interface_spacing", support_interface_spacing)
        set_val("support_interface_top_layers", support_interface_top_layers, as_int=True)
        set_2dp("support_object_xy_distance", support_object_xy_distance)
        set_val("support_xy_overrides_z", support_xy_overrides_z)

        # Brim
        set_val("brim_width", brim_width)
        set_2dp("brim_object_gap", brim_object_gap)

        # Wipe
        set_val("role_based_wipe_speed", role_based_wipe_speed, as_int=True)
        set_val("wipe_on_loops", wipe_on_loops, as_int=True)

        # Prime tower (geométrico)
        set_val("enable_prime_tower", enable_prime_tower, as_int=True)
        set_val("prime_tower_width", prime_tower_width, as_int=True)
        set_val("prime_tower_brim_width", prime_tower_brim_width, as_int=True)
        set_val("prime_volume", prime_volume, as_int=True)

        # Flush (sem flush_multiplier — exclusão proposital)
        set_val("flush_into_infill", flush_into_infill, as_int=True)
        set_val("flush_into_objects", flush_into_objects, as_int=True)
        set_val("flush_into_support", flush_into_support, as_int=True)

        # Bloco CFS/multi-material materializado explícito (não só via herança):
        # garante que o reconhecimento de multifilamento do slicer não dependa da
        # resolução da cadeia de inherits em runtime. wiping_volumes_extruders é a
        # matriz de purga por tool, central no CFS.
        set_val("single_extruder_multi_material_priming", single_extruder_multi_material_priming)
        set_val("wiping_volumes_extruders", wiping_volumes_extruders)
        set_val("wipe_tower_bridging", wipe_tower_bridging)
        set_val("wipe_tower_cone_angle", wipe_tower_cone_angle)
        set_val("wipe_tower_extra_spacing", wipe_tower_extra_spacing)
        set_val("wipe_tower_no_sparse_layers", wipe_tower_no_sparse_layers)
        set_val("wipe_tower_rotation_angle", wipe_tower_rotation_angle)
        set_val("prime_tower_enhance_type", prime_tower_enhance_type)
        set_val("ooze_prevention", ooze_prevention)

        # ironing_type sempre explícito (inclusive "no ironing"): não depender do
        # preset pai para desligar o ironing (paridade com o export do CP).
        if ironing_type:
            data["ironing_type"] = str(ironing_type)
        if ironing_type and ironing_type != "no ironing":
            set_val("ironing_speed", ironing_speed)
            # ironing_flow é string percentual ("50%"/"7%") — atribuir direto.
            if ironing_flow is not None:
                data["ironing_flow"] = str(ironing_flow)
            # ironing_spacing: preservar 2 casas (set_val arredonda a 1 casa e
            # colapsa 0.15→0.1 / 0.12→0.1 — corrupção silenciosa).
            if ironing_spacing is not None:
                sp = float(ironing_spacing)
                data["ironing_spacing"] = str(int(sp)) if sp == int(sp) else str(round(sp, 2))
            if ironing_pattern is not None:
                data["ironing_pattern"] = str(ironing_pattern)
            if ironing_angle is not None:
                data["ironing_angle"] = str(ironing_angle)

        # ZAA (Z-layer anti-aliasing / Z contouring): só emitir quando ligado
        # (Detail). Espelha o guard do ironing — demais profile types não
        # declaram zaa_* e ficam sem as chaves.
        if zaa_enabled and str(zaa_enabled).strip() not in {"", "0"}:
            data["zaa_enabled"] = str(zaa_enabled)
            set_val("zaa_minimize_perimeter_height", zaa_minimize_perimeter_height)
            set_val("zaa_min_z", zaa_min_z)

        if infill_density:
            # Orca uses "15" not "15%"
            data["sparse_infill_density"] = str(infill_density).replace("%", "")

        if infill_pattern:
            data["sparse_infill_pattern"] = str(infill_pattern)

        json_path = out_dir / f"{orca_name}.json"
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=4, ensure_ascii=False)
        exported += 1

    info(f"Exportados: {exported} perfis de processo Orca")


# =============================================================================
# MAIN
# =============================================================================

def main():
    parser = argparse.ArgumentParser(description="FilamentDB â Build Pipeline")
    parser.add_argument("--only-db", action="store_true", help="Apenas cria banco (sem export)")
    parser.add_argument("--only-export", action="store_true", help="Apenas exporta (banco ja existe)")
    parser.add_argument(
        "--validate", dest="validate", action="store_true", default=True,
        help="Valida invariantes dos perfis de processo (LIGADO por padrão)",
    )
    parser.add_argument(
        "--no-validate", dest="validate", action="store_false",
        help="Pula a validação de invariantes dos perfis de processo",
    )
    args = parser.parse_args()

    print()
    print("=" * 60)
    print("  FilamentDB â Build Pipeline")
    print("=" * 60)
    print()

    if args.only_export:
        export_filaments()
        export_processes()
        export_orca_filaments()
        export_orca_processes()
    elif args.only_db:
        create_schema()
        seed_filaments()
        seed_processes(validate_profiles=args.validate)
    else:
        create_schema()
        seed_filaments()
        seed_processes(validate_profiles=args.validate)
        export_filaments()
        export_processes()
        export_orca_filaments()
        export_orca_processes()

    print()
    info("Build concluido com sucesso!")
    print()


if __name__ == "__main__":
    main()
