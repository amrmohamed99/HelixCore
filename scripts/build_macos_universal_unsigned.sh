#!/usr/bin/env bash
# Build and inspect the intentionally unsigned macOS Universal distribution.
# This script is deliberately separate from build_macos_package.sh: it never
# asks for a signing identity or a notarization profile.
set -euo pipefail

die() { printf 'error: %s\n' "$*" >&2; exit 1; }
usage() {
  cat >&2 <<'EOF'
usage: bash scripts/build_macos_universal_unsigned.sh \
  --x64-backend <frozen backend/> --arm64-backend <frozen backend/> \
  --x64-tools <macos-tools/x64/> --arm64-tools <macos-tools/arm64/> \
  --output <new output directory>
EOF
  exit 2
}

[[ "$(uname -s)" == "Darwin" ]] || die "a native macOS host is required"
: "${HELIX_RELEASE_COMMIT:?Set HELIX_RELEASE_COMMIT to the reviewed 40-character commit hash.}"
[[ "$HELIX_RELEASE_COMMIT" =~ ^[a-f0-9]{40}$ ]] || die "HELIX_RELEASE_COMMIT must be 40 lowercase hexadecimal characters"

x64_backend=''
arm64_backend=''
x64_tools=''
arm64_tools=''
requested_output=''
while [[ $# -gt 0 ]]; do
  case "$1" in
    --x64-backend|--arm64-backend|--x64-tools|--arm64-tools|--output)
      [[ $# -ge 2 ]] || usage
      case "$1" in
        --x64-backend) x64_backend=$2 ;;
        --arm64-backend) arm64_backend=$2 ;;
        --x64-tools) x64_tools=$2 ;;
        --arm64-tools) arm64_tools=$2 ;;
        --output) requested_output=$2 ;;
      esac
      shift 2 ;;
    *) usage ;;
  esac
done
[[ -n "$x64_backend" && -n "$arm64_backend" && -n "$x64_tools" && -n "$arm64_tools" && -n "$requested_output" ]] || usage

script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
repo=$(cd "$script_dir/.." && pwd -P)
caller=$PWD
[[ "$requested_output" = /* ]] || requested_output="$caller/$requested_output"
output_parent=$(cd "$(dirname "$requested_output")" && pwd -P)
output="$output_parent/$(basename "$requested_output")"
case "$output/" in
  "$repo/"*|"$repo") die "output must be strictly outside the Git checkout" ;;
esac
[[ ! -e "$output" ]] || die "output directory already exists: $output"

cd "$repo"
[[ "$(git rev-parse HEAD)" == "$HELIX_RELEASE_COMMIT" ]] || die "HEAD does not match HELIX_RELEASE_COMMIT"
[[ -z "$(git status --porcelain --untracked-files=normal)" ]] || die "build requires a clean Git checkout"
mkdir -p "$output"

abs_dir() {
  local value=$1
  [[ -d "$value" ]] || die "directory not found: $value"
  (cd "$value" && pwd -P)
}
x64_backend=$(abs_dir "$x64_backend")
arm64_backend=$(abs_dir "$arm64_backend")
x64_tools=$(abs_dir "$x64_tools")
arm64_tools=$(abs_dir "$arm64_tools")

command -v xcrun >/dev/null || die "xcrun is required"
command -v hdiutil >/dev/null || die "hdiutil is required"
command -v node >/dev/null || die "node is required"
python="${HELIX_MACOS_PYTHON:-python3}"
command -v "$python" >/dev/null || die "native Python executable missing: $python"
[[ -f frontend/node_modules/electron-builder/cli.js ]] || die "run npm ci in frontend first"

backend_arch() { xcrun lipo -archs "$1" | tr ' ' '\n' | sed '/^$/d'; }
require_thin_arch() {
  local binary=$1 expected=$2 actual
  [[ -f "$binary" ]] || die "missing binary: $binary"
  actual=$(backend_arch "$binary")
  [[ "$actual" == "$expected" ]] || die "$(basename "$binary") architecture is $actual; expected $expected"
}
x64_backend_bin="$x64_backend/backend"
arm64_backend_bin="$arm64_backend/backend"
x64_vina="$x64_tools/vina"
arm64_vina="$arm64_tools/vina"
require_thin_arch "$x64_backend_bin" x86_64
require_thin_arch "$arm64_backend_bin" arm64
require_thin_arch "$x64_vina" x86_64
require_thin_arch "$arm64_vina" arm64
[[ -f "$x64_tools/LICENSE.AutoDock-Vina.txt" && -f "$arm64_tools/LICENSE.AutoDock-Vina.txt" ]] || die "both Vina license files are required"
cmp -s "$x64_tools/LICENSE.AutoDock-Vina.txt" "$arm64_tools/LICENSE.AutoDock-Vina.txt" || die "Vina license files differ"

stage=$(mktemp -d "${TMPDIR:-/tmp}/helixcore-universal-stage.XXXXXX")
mountpoint=''
attached=0
cleanup() {
  if [[ "$attached" == 1 ]]; then
    hdiutil detach "$mountpoint" -force >/dev/null 2>&1 || true
  fi
  [[ -z "$mountpoint" ]] || rm -rf "$mountpoint"
  rm -rf "$stage"
}
trap cleanup EXIT
mkdir -p "$stage/backend/x64" "$stage/backend/arm64" "$stage/tools"
cp -R -P "$x64_backend/." "$stage/backend/x64/"
cp -R -P "$arm64_backend/." "$stage/backend/arm64/"
"$python" scripts/fix_macos_macho_zerofill.py "$stage/backend/x64" "$stage/backend/arm64"
cp "$x64_tools/LICENSE.AutoDock-Vina.txt" "$stage/tools/LICENSE.AutoDock-Vina.txt"
xcrun lipo "$x64_vina" "$arm64_vina" -create -output "$stage/tools/vina"
chmod +x "$stage/tools/vina" "$stage/backend/x64/backend" "$stage/backend/arm64/backend"
universal_vina_arches=$(backend_arch "$stage/tools/vina")
[[ "$universal_vina_arches" == *x86_64* && "$universal_vina_arches" == *arm64* ]] || die "merged Vina is not Universal: $universal_vina_arches"

version=$(node -p 'require("./frontend/package.json").version')
[[ "$version" == 1.0.0 ]] || die "frontend/package.json must be version 1.0.0 (found $version)"
{
  printf 'commit=%s\nversion=%s\narchitecture=universal (x86_64 + arm64)\n' "$HELIX_RELEASE_COMMIT" "$version"
  sw_vers
  uname -a
  xcodebuild -version
  "$python" --version
  node --version
  npm --version
  "$python" -m pip list --format=freeze
} > "$output/build-environment.txt"

cat > "$output/unsigned-status.txt" <<EOF
Helix Core ${version} macOS Universal artifact status

This disk image is intentionally unsigned and open-source.
No Developer ID certificate, signing secret, or notarization profile is used.
macOS may apply a certificate-free ad hoc signature as an execution detail on
Apple Silicon; that is distinct from Developer ID distribution signing and does
not provide Gatekeeper trust or notarization.
On first launch, users should open the app from Finder and choose Open in the
Gatekeeper warning (or use System Settings > Privacy & Security > Open Anyway)
after verifying the published SHA-256 checksum.
EOF

# electron-builder joins extraResources.from with projectDir (frontend/) before
# expanding ${env.*}, so pass HELIX_UNIVERSAL_STAGE relative to frontend/.
stage_rel=$("$python" -c 'import os, sys; print(os.path.relpath(sys.argv[1], sys.argv[2]))' "$stage" "$repo/frontend")
export HELIX_UNIVERSAL_STAGE="$stage_rel"
export CSC_IDENTITY_AUTO_DISCOVERY=false
(
  cd frontend
  npm run build
  node node_modules/electron-builder/cli.js \
    --config electron-builder.macos-universal-unsigned.yml \
    --mac dmg --universal --publish never \
    "-c.directories.output=$output"
)

dmg="$output/HelixCore-${version}-macos-universal.dmg"
[[ -f "$dmg" ]] || die "expected Universal DMG was not produced: $dmg"
mountpoint=$(mktemp -d "${TMPDIR:-/tmp}/helixcore-universal-mount.XXXXXX")
hdiutil attach "$dmg" -nobrowse -readonly -mountpoint "$mountpoint" >/dev/null
attached=1
apps=("$mountpoint"/*.app)
[[ ${#apps[@]} == 1 && -d "${apps[0]}" ]] || die "expected one app in mounted Universal DMG"
case "$(uname -m)" in
  arm64) smoke_arch=arm64 ;;
  x86_64) smoke_arch=x64 ;;
  *) die "unsupported native macOS architecture: $(uname -m)" ;;
esac
"$python" scripts/smoke_macos_universal_dmg.py \
  --app "${apps[0]}" --arch "$smoke_arch" --expected-version "$version" --inspect-only \
  --json-out "$output/macos-universal-smoke.json" --log "$output/macos-universal-smoke.log"
(cd "$output" && shasum -a 256 "$(basename "$dmg")" > SHA256SUMS.txt)
printf 'Built unsigned Universal disk image: %s\n' "$dmg"
