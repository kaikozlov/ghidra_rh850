#!/usr/bin/env bash
# Shared, cached, fail-closed isolated Ghidra environment setup.
# Source as: source tools/lib/ghidra_env.sh [none|source|full] [manifest]

_GHIDRA_ENV_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
ROOT="$_GHIDRA_ENV_ROOT"
# shellcheck disable=SC1091
source "$ROOT/tools/lib/build_paths.sh"
_GHIDRA_ENV_CANONICAL=1
if [[ -n "${GHIDRA_PROCESSOR_ENV_FILE+x}" ]]; then
  _GHIDRA_ENV_CANONICAL=0
fi
_GHIDRA_ENV_FILE="${GHIDRA_PROCESSOR_ENV_FILE:-$BUILD_CACHE/ghidra-processor.env}"
_GHIDRA_INSTALL="${GHIDRA_INSTALL_SCRIPT:-$_GHIDRA_ENV_ROOT/tools/project/install_v850_extension.sh}"
_GHIDRA_CALLER_JAVA_OPTIONS="${GHIDRA_JAVA_OPTIONS:-}"
_GHIDRA_CALLER_HEADLESS_JAVA_OPTIONS="${GHIDRA_HEADLESS_JAVA_OPTIONS:-}"
_GHIDRA_BUILTIN_FINGERPRINT="$_GHIDRA_ENV_ROOT/tools/project/fingerprint_processor.py"
_GHIDRA_FINGERPRINT="${GHIDRA_FINGERPRINT_TOOL:-$_GHIDRA_BUILTIN_FINGERPRINT}"
_GHIDRA_FINGERPRINT_MODE="${1:-none}"
_GHIDRA_REQUESTED_MANIFEST="${2:-}"

case "$_GHIDRA_FINGERPRINT_MODE" in
  none|source|full) ;;
  *)
    echo "ERROR: unknown fingerprint mode: $_GHIDRA_FINGERPRINT_MODE" >&2
    echo "Usage: source ghidra_env.sh [none|source|full] [manifest-path]" >&2
    exit 1
    ;;
esac

_source_processor_env() {
  [[ -f "$_GHIDRA_ENV_FILE" ]] || return 1
  # shellcheck disable=SC1090
  source "$_GHIDRA_ENV_FILE"
}

_cached_env_is_current() {
  _source_processor_env || return 1
  [[ "${GHIDRA_VERSION:-}" == "12.2" ]] || return 1
  [[ "${GHIDRA_CLI_VERSION:-}" == "0.2.1" ]] || return 1
  [[ -d "${GHIDRA_HOME:-}" ]] || return 1
  [[ -f "$GHIDRA_HOME/Ghidra/application.properties" ]] || return 1
  local application_properties="$GHIDRA_HOME/Ghidra/application.properties"
  [[ -f "${V850_EXT_DIR:-}/data/languages/v850e3.sla" ]] || return 1
  [[ -f "${PROCESSOR_MANIFEST:-}" ]] || return 1
  local manifest_args=(--source-only --expect "$PROCESSOR_MANIFEST")
  if ((_GHIDRA_ENV_CANONICAL)); then
    [[ "${GHIDRA_ISOLATED_HOME:-}" == "$BUILD_CACHE/ghidra-home" ]] || return 1
    [[ "${V850_EXT_DIR:-}" == "$BUILD_CACHE/ghidra-home/Library/ghidra/ghidra_12.2_PUBLIC/Extensions/Renesas_v850" ]] || return 1
    # Env files without the pinned settings root predate the installer's pin.
    [[ " $GHIDRA_JAVA_OPTIONS " == *" -Dapplication.settingsdir=$BUILD_CACHE/ghidra-home/Library "* ]] || return 1
    [[ "${V850_BUILD_DIR:-}" == "$BUILD_CACHE/processor-extension-src/Renesas_v850" ]] || return 1
    [[ "${PROCESSOR_MANIFEST:-}" == "$BUILD_OUT/processor_manifest.json" ]] || return 1
    [[ "${GHIDRA_EMULATION_PATCH:-}" == "$BUILD_CACHE/ghidra-runtime-patches/EmulationSymbolsCache" ]] || return 1
    [[ -f "$GHIDRA_EMULATION_PATCH/Module.manifest" ]] || return 1
    local patch_class="$GHIDRA_EMULATION_PATCH/bin/main/ghidra/pcode/exec/SymbolsCache.class"
    [[ -f "$patch_class" ]] || return 1
    local slab_build
    slab_build=$(cd "$BUILD_CACHE/ghidra-runtime-patches" && pwd -P) || return 1
    [[ "${GHIDRA_P1ME_SLAB_MODULE:-}" == "$slab_build"/coherent-slab.*/EmulationCoherentSlab ]] || return 1
    [[ -f "$GHIDRA_P1ME_SLAB_MODULE/Module.manifest" ]] || return 1
    local slab_class="$GHIDRA_P1ME_SLAB_MODULE/bin/main/ghidra/generic/util/datastruct/SemisparseByteArray.class"
    [[ -f "$slab_class" ]] || return 1
    [[ -n "${GHIDRA_P1ME_RUNTIME_ID:-}" ]] || return 1
    [[ -z "${GHIDRA_P1ME_WINDOWGRAPH_RUNNER:-}" || -f "$GHIDRA_P1ME_WINDOWGRAPH_RUNNER" ]] || return 1
    local cache_args=(--check-cached-runtime
      "$application_properties" "${GHIDRA_EMULATION_PATCH_SOURCE_SHA256:-}"
      "$patch_class" "${GHIDRA_EMULATION_PATCH_SHA256:-}"
      "$slab_class" "${GHIDRA_P1ME_SLAB_CLASS_SHA256:-}"
      "${GHIDRA_P1ME_RUNTIME_SOURCE_SHA256:-}")
    # The normal path checks the version, runtime digests, and source manifest
    # in one interpreter. Overrides still receive their original arguments.
    if [[ "$_GHIDRA_FINGERPRINT" == "$_GHIDRA_BUILTIN_FINGERPRINT" ]]; then
      cache_args+=("${manifest_args[@]}")
    fi
    python3 "$_GHIDRA_BUILTIN_FINGERPRINT" "${cache_args[@]}" >/dev/null 2>&1 || return 1
    [[ "$_GHIDRA_FINGERPRINT" != "$_GHIDRA_BUILTIN_FINGERPRINT" ]] || return 0
  else
    [[ "$(awk -F= '$1 == "application.version" { print $2 }' "$application_properties")" == "12.2" ]] || return 1
  fi
  python3 "$_GHIDRA_FINGERPRINT" "${manifest_args[@]}" >/dev/null 2>&1
}

_refresh_processor_env() {
  # A caller ahead of us may already have repaired the cache.
  if [[ "${GHIDRA_ENV_FORCE_REBUILD:-0}" != "1" ]] && _cached_env_is_current; then
    return 0
  fi
  # A stale migrated env file may have exported pre-layout paths into this shell.
  # Clear those values before invoking the canonical installer so stale cache
  # metadata cannot redirect the rebuild back into legacy build/* locations.
  if ((_GHIDRA_ENV_CANONICAL)); then
    unset GHIDRA_ISOLATED_HOME V850_EXT_DIR V850_BUILD_DIR PROCESSOR_MANIFEST
    unset GHIDRA_VERSION GHIDRA_CLI_VERSION
    export GHIDRA_JAVA_OPTIONS="$_GHIDRA_CALLER_JAVA_OPTIONS"
    export GHIDRA_HEADLESS_JAVA_OPTIONS="$_GHIDRA_CALLER_HEADLESS_JAVA_OPTIONS"
  fi
  [[ -x "$_GHIDRA_INSTALL" ]] || {
    echo "ERROR: processor installer is not executable: $_GHIDRA_INSTALL" >&2
    return 1
  }
  "$_GHIDRA_INSTALL" >&2 || return "$?"
  [[ -f "$_GHIDRA_ENV_FILE" ]] || {
    echo "ERROR: processor installer did not write env file: $_GHIDRA_ENV_FILE" >&2
    return 1
  }
  # A successful installer exit is not enough.
  _cached_env_is_current || {
    echo "ERROR: isolated Ghidra processor environment is missing or stale after install" >&2
    return 1
  }
}

if [[ "${GHIDRA_ENV_FORCE_REBUILD:-0}" == "1" ]] || ! _cached_env_is_current; then
  # shellcheck disable=SC1091
  source "$_GHIDRA_ENV_ROOT/tools/lib/ghidra_install_lock.sh"
  _ghidra_with_install_lock _refresh_processor_env || exit "$?"
fi

ROOT="$_GHIDRA_ENV_ROOT"
export ROOT GHIDRA_HOME GHIDRA_ISOLATED_HOME V850_EXT_DIR V850_BUILD_DIR
export PROCESSOR_MANIFEST GHIDRA_VERSION GHIDRA_CLI_VERSION
export GHIDRA_EMULATION_PATCH GHIDRA_EMULATION_PATCH_SHA256
export GHIDRA_EMULATION_PATCH_SOURCE_SHA256
export GHIDRA_JAVA_OPTIONS GHIDRA_HEADLESS_JAVA_OPTIONS
export GHIDRA_ENV_READY=1

_GHIDRA_MANIFEST="${_GHIDRA_REQUESTED_MANIFEST:-$PROCESSOR_MANIFEST}"
case "$_GHIDRA_FINGERPRINT_MODE" in
  none)
    ;;
  source)
    [[ -f "$_GHIDRA_MANIFEST" ]] || {
      echo "ERROR: manifest not found for source fingerprint: $_GHIDRA_MANIFEST" >&2
      exit 1
    }
    python3 "$_GHIDRA_FINGERPRINT" \
      --source-only --expect "$_GHIDRA_MANIFEST" >&2
    ;;
  full)
    [[ -f "$_GHIDRA_MANIFEST" ]] || {
      echo "ERROR: manifest not found for full fingerprint: $_GHIDRA_MANIFEST" >&2
      exit 1
    }
    python3 "$_GHIDRA_FINGERPRINT" \
      --expect "$_GHIDRA_MANIFEST" \
      --ghidra-version "$GHIDRA_VERSION" \
      --cli-version "$GHIDRA_CLI_VERSION" \
      --sla "$V850_EXT_DIR/data/languages/v850e3.sla" >&2
    ;;
esac
