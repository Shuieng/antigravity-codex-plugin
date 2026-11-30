#!/usr/bin/env bash
set -euo pipefail

SCRIPT_SOURCE="${BASH_SOURCE[0]}"
while [[ -L "${SCRIPT_SOURCE}" ]]; do
  SCRIPT_DIR="$(cd -P "$(dirname "${SCRIPT_SOURCE}")" && pwd)"
  SCRIPT_SOURCE="$(readlink "${SCRIPT_SOURCE}")"
  [[ "${SCRIPT_SOURCE}" != /* ]] && SCRIPT_SOURCE="${SCRIPT_DIR}/${SCRIPT_SOURCE}"
done
REPO_ROOT="$(cd -P "$(dirname "${SCRIPT_SOURCE}")/.." && pwd)"

GEMINI_CONFIG_DIR="${GEMINI_CONFIG_DIR:-${HOME}/.gemini/config}"
CACHE_BASE="${XDG_CACHE_HOME:-${HOME}/.cache}"
CODEX_DELEGATE_CACHE_DIR="${CODEX_DELEGATE_CACHE_DIR:-${CACHE_BASE}/codex-delegate}"

PLUGIN_NAME="codex-delegate"
PLUGIN_DIR="${GEMINI_CONFIG_DIR}/plugins/${PLUGIN_NAME}"
STANDALONE_SKILL_PATH="${GEMINI_CONFIG_DIR}/skills/codex-roundtable"
BACKUP_ROOT="${CODEX_DELEGATE_CACHE_DIR}/backup"
BACKUP_SKILL_PATH="${BACKUP_ROOT}/codex-roundtable"
BACKUP_MANIFEST="${BACKUP_ROOT}/manifest.json"
RUNTIME_ITEMS=(
  "plugin.json"
  "README.md"
  "assets"
  "rules"
  "skills"
)

json_escape() {
  local s="$1"
  s="${s//\\/\\\\}"
  s="${s//\"/\\\"}"
  s="${s//$'\n'/\\n}"
  printf '%s' "${s}"
}

usage() {
  cat <<'EOF'
Usage: install_local.sh [install|uninstall|status|--help] [--json]

Manage local installation of the codex-delegate Antigravity plugin.

Subcommands:
  install     Symlink clean runtime plugin assets and back up standalone codex-roundtable (default)
  uninstall   Remove plugin symlinks and restore backed-up standalone codex-roundtable
  status      Show plugin directory, symlink targets, and backup state
  -h, --help  Show this help message

Environment Variables:
  GEMINI_CONFIG_DIR         Antigravity config root (default: $HOME/.gemini/config)
  CODEX_DELEGATE_CACHE_DIR  Plugin cache/backup root (default: ${XDG_CACHE_HOME:-$HOME/.cache}/codex-delegate)
EOF
}

is_runtime_item() {
  local candidate="$1"
  local item
  for item in "${RUNTIME_ITEMS[@]}"; do
    if [[ "${candidate}" == "${item}" ]]; then
      return 0
    fi
  done
  return 1
}

backup_standalone_skill_if_present() {
  if [[ ! -e "${STANDALONE_SKILL_PATH}" && ! -L "${STANDALONE_SKILL_PATH}" ]]; then
    return 0
  fi

  mkdir -p "${BACKUP_ROOT}"
  local now_iso
  now_iso="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"

  if [[ ! -e "${BACKUP_SKILL_PATH}" && ! -L "${BACKUP_SKILL_PATH}" ]]; then
    local src_type="directory"
    if [[ -L "${STANDALONE_SKILL_PATH}" ]]; then
      src_type="symlink"
    elif [[ -f "${STANDALONE_SKILL_PATH}" ]]; then
      src_type="file"
    fi
    mv "${STANDALONE_SKILL_PATH}" "${BACKUP_SKILL_PATH}"
    cat > "${BACKUP_MANIFEST}" <<EOF
{
  "backed_up_at": "$(json_escape "${now_iso}")",
  "original_path": "$(json_escape "${STANDALONE_SKILL_PATH}")",
  "backup_path": "$(json_escape "${BACKUP_SKILL_PATH}")",
  "source_type": "${src_type}"
}
EOF
    echo "[OK] Backed up standalone skill ${STANDALONE_SKILL_PATH} -> ${BACKUP_SKILL_PATH}"
  else
    local stamp extra_dst
    stamp="$(date -u +"%Y%m%dT%H%M%SZ")-$$"
    extra_dst="${BACKUP_ROOT}/codex-roundtable.${stamp}"
    mv "${STANDALONE_SKILL_PATH}" "${extra_dst}"
    echo "[OK] Preserved primary backup at ${BACKUP_SKILL_PATH}; archived duplicate standalone skill -> ${extra_dst}"
  fi
}

do_install() {
  local item existing base dst
  for item in "${RUNTIME_ITEMS[@]}"; do
    if [[ ! -e "${REPO_ROOT}/${item}" ]]; then
      echo "Error: Missing required runtime asset: ${REPO_ROOT}/${item}" >&2
      exit 1
    fi
  done

  backup_standalone_skill_if_present

  if [[ -L "${PLUGIN_DIR}" ]]; then
    rm -f "${PLUGIN_DIR}"
  elif [[ -e "${PLUGIN_DIR}" && ! -d "${PLUGIN_DIR}" ]]; then
    rm -f "${PLUGIN_DIR}"
  fi
  mkdir -p "${PLUGIN_DIR}"

  while IFS= read -r -d '' existing; do
    base="$(basename "${existing}")"
    if ! is_runtime_item "${base}"; then
      if [[ -L "${existing}" ]]; then
        rm -f "${existing}"
      else
        rm -rf "${existing}"
      fi
    fi
  done < <(find "${PLUGIN_DIR}" -mindepth 1 -maxdepth 1 -print0)

  for item in "${RUNTIME_ITEMS[@]}"; do
    dst="${PLUGIN_DIR}/${item}"
    if [[ -L "${dst}" ]]; then
      rm -f "${dst}"
    elif [[ -e "${dst}" ]]; then
      rm -rf "${dst}"
    fi
    ln -s "${REPO_ROOT}/${item}" "${dst}"
  done

  echo "[OK] Installed ${PLUGIN_NAME} at ${PLUGIN_DIR}"
}

do_uninstall() {
  if [[ -L "${PLUGIN_DIR}" ]]; then
    rm -f "${PLUGIN_DIR}"
    echo "[OK] Removed plugin symlink ${PLUGIN_DIR}"
  elif [[ -d "${PLUGIN_DIR}" ]]; then
    find "${PLUGIN_DIR}" -mindepth 1 -maxdepth 1 -type l -exec rm -f {} +
    rm -rf "${PLUGIN_DIR}"
    echo "[OK] Removed plugin directory ${PLUGIN_DIR}"
  elif [[ -e "${PLUGIN_DIR}" ]]; then
    rm -f "${PLUGIN_DIR}"
    echo "[OK] Removed ${PLUGIN_DIR}"
  else
    echo "[OK] Plugin ${PLUGIN_NAME} already absent at ${PLUGIN_DIR}"
  fi

  if [[ -e "${BACKUP_SKILL_PATH}" || -L "${BACKUP_SKILL_PATH}" ]]; then
    if [[ ! -e "${STANDALONE_SKILL_PATH}" && ! -L "${STANDALONE_SKILL_PATH}" ]]; then
      mkdir -p "$(dirname "${STANDALONE_SKILL_PATH}")"
      mv "${BACKUP_SKILL_PATH}" "${STANDALONE_SKILL_PATH}"
      rm -f "${BACKUP_MANIFEST}"
      rmdir "${BACKUP_ROOT}" 2>/dev/null || true
      echo "[OK] Restored standalone skill ${STANDALONE_SKILL_PATH}"
    else
      echo "[WARN] Standalone skill already exists at ${STANDALONE_SKILL_PATH}; preserved backup at ${BACKUP_SKILL_PATH}"
    fi
  fi
}

resolve_symlink_target() {
  local link_path="$1"
  local raw_target link_dir
  raw_target="$(readlink "${link_path}")"
  if [[ "${raw_target}" != /* ]]; then
    link_dir="$(cd -P "$(dirname "${link_path}")" && pwd)"
    raw_target="${link_dir}/${raw_target}"
  fi
  printf '%s' "${raw_target}"
}

do_status() {
  local json_mode="$1"
  local plugin_dir_exists="false"
  local installed="false"
  local all_links_valid="true"
  local standalone_present="false"
  local backup_present="false"
  local manifest_present="false"
  local item link_path resolved expected idx total val comma

  if [[ -d "${PLUGIN_DIR}" && ! -L "${PLUGIN_DIR}" ]]; then
    plugin_dir_exists="true"
  fi

  if [[ -e "${STANDALONE_SKILL_PATH}" || -L "${STANDALONE_SKILL_PATH}" ]]; then
    standalone_present="true"
  fi

  if [[ -e "${BACKUP_SKILL_PATH}" || -L "${BACKUP_SKILL_PATH}" ]]; then
    backup_present="true"
  fi

  if [[ -f "${BACKUP_MANIFEST}" ]]; then
    manifest_present="true"
  fi

  local link_targets=()
  for item in "${RUNTIME_ITEMS[@]}"; do
    link_path="${PLUGIN_DIR}/${item}"
    expected="${REPO_ROOT}/${item}"
    if [[ "${plugin_dir_exists}" == "true" && -L "${link_path}" ]]; then
      resolved="$(resolve_symlink_target "${link_path}")"
      link_targets+=("${resolved}")
      if [[ ! -e "${link_path}" || "${resolved}" != "${expected}" ]]; then
        all_links_valid="false"
      fi
    else
      link_targets+=("")
      all_links_valid="false"
    fi
  done

  if [[ "${plugin_dir_exists}" == "true" && "${all_links_valid}" == "true" ]]; then
    installed="true"
  fi

  if [[ "${json_mode}" == "true" ]]; then
    printf '{\n'
    printf '  "installed": %s,\n' "${installed}"
    printf '  "repo_root": "%s",\n' "$(json_escape "${REPO_ROOT}")"
    printf '  "gemini_config_dir": "%s",\n' "$(json_escape "${GEMINI_CONFIG_DIR}")"
    printf '  "plugin_dir": "%s",\n' "$(json_escape "${PLUGIN_DIR}")"
    printf '  "plugin_dir_exists": %s,\n' "${plugin_dir_exists}"
    printf '  "symlinks": {\n'
    total="${#RUNTIME_ITEMS[@]}"
    for ((idx = 0; idx < total; idx++)); do
      comma=","
      if ((idx == total - 1)); then
        comma=""
      fi
      val="${link_targets[$idx]}"
      if [[ -n "${val}" ]]; then
        printf '    "%s": "%s"%s\n' "$(json_escape "${RUNTIME_ITEMS[$idx]}")" "$(json_escape "${val}")" "${comma}"
      else
        printf '    "%s": null%s\n' "$(json_escape "${RUNTIME_ITEMS[$idx]}")" "${comma}"
      fi
    done
    printf '  },\n'
    printf '  "standalone_skill_path": "%s",\n' "$(json_escape "${STANDALONE_SKILL_PATH}")"
    printf '  "standalone_skill_present": %s,\n' "${standalone_present}"
    printf '  "backup_path": "%s",\n' "$(json_escape "${BACKUP_SKILL_PATH}")"
    printf '  "backup_present": %s,\n' "${backup_present}"
    printf '  "backup_manifest_present": %s\n' "${manifest_present}"
    printf '}\n'
    return 0
  fi

  echo "installed: ${installed}"
  echo "repo_root: ${REPO_ROOT}"
  echo "gemini_config_dir: ${GEMINI_CONFIG_DIR}"
  echo "plugin_dir: ${PLUGIN_DIR}"
  echo "plugin_dir_exists: ${plugin_dir_exists}"
  for ((idx = 0; idx < ${#RUNTIME_ITEMS[@]}; idx++)); do
    val="${link_targets[$idx]}"
    if [[ -n "${val}" ]]; then
      echo "symlink_${RUNTIME_ITEMS[$idx]}: ${val}"
    else
      echo "symlink_${RUNTIME_ITEMS[$idx]}: missing"
    fi
  done
  echo "standalone_skill_path: ${STANDALONE_SKILL_PATH}"
  echo "standalone_skill_present: ${standalone_present}"
  echo "backup_path: ${BACKUP_SKILL_PATH}"
  echo "backup_present: ${backup_present}"
  echo "backup_manifest_present: ${manifest_present}"
}

SUBCOMMAND="install"
JSON_MODE="false"
if [[ $# -gt 0 ]]; then
  case "$1" in
    -h|--help|help)
      usage
      exit 0
      ;;
    install|uninstall|status)
      SUBCOMMAND="$1"
      shift
      ;;
    *)
      echo "Error: Unknown subcommand or option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
fi

while [[ $# -gt 0 ]]; do
  case "$1" in
    --json)
      if [[ "${SUBCOMMAND}" != "status" ]]; then
        echo "Error: --json is only supported with the 'status' subcommand." >&2
        usage >&2
        exit 2
      fi
      JSON_MODE="true"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Error: Unexpected argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

case "${SUBCOMMAND}" in
  install)
    do_install
    ;;
  uninstall)
    do_uninstall
    ;;
  status)
    do_status "${JSON_MODE}"
    ;;
esac
