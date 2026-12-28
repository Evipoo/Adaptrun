#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
FORMAL_DIR="${ROOT_DIR}/formal"
SPEC="${1:-${FORMAL_DIR}/EngineCacheRestore.tla}"
CFG="${2:-${SPEC%.tla}.cfg}"

TLA_VERSION="1.7.4"
TLA_URL="https://github.com/tlaplus/tlaplus/releases/download/v${TLA_VERSION}/tla2tools.jar"
TLA_SHA256="936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88"

find_jar() {
    if [[ -n "${TLA2TOOLS:-}" && -f "${TLA2TOOLS}" ]]; then
        echo "${TLA2TOOLS}"
        return 0
    fi
    local candidates=(
        "${FORMAL_DIR}/.cache/tla2tools-${TLA_VERSION}.jar"
        "${HOME}/.local/share/tla/tla2tools-${TLA_VERSION}.jar"
    )
    for c in "${candidates[@]}"; do
        if [[ -f "${c}" ]]; then
            echo "${c}"
            return 0
        fi
    done
    mkdir -p "${FORMAL_DIR}/.cache"
    local dest="${FORMAL_DIR}/.cache/tla2tools-${TLA_VERSION}.jar"
    echo "Downloading pinned tla2tools.jar v${TLA_VERSION}..." >&2
    curl -fsSL -o "${dest}.tmp" "${TLA_URL}"
    echo "${TLA_SHA256}  ${dest}.tmp" | sha256sum -c - >&2
    mv "${dest}.tmp" "${dest}"
    echo "${dest}"
}

JAR="$(find_jar)"
JAVA_BIN="${JAVA:-java}"
METADIR="$(mktemp -d)"
trap 'rm -rf "${METADIR}"' EXIT

exec "${JAVA_BIN}" -XX:+UseParallelGC -cp "${JAR}" tlc2.TLC \
    -workers 1 -fp 0 -lncheck final \
    -metadir "${METADIR}" \
    -config "${CFG}" \
    "${SPEC}"
