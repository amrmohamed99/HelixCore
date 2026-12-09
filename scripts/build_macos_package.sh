#!/usr/bin/env bash
# Run manually on an authorized native Mac after source review.
set -euo pipefail

die() { printf 'error: %s\n' "$*" >&2; exit 1; }

[[ $# == 2 ]] || die "usage: bash scripts/build_macos_package.sh x64|arm64 NEW_OUTPUT_DIRECTORY"
arch=$1
requested_output=$2
case "$arch" in
  x64) macho=x86_64 ;;
  arm64) macho=arm64 ;;
  *) die "expected x64 or arm64" ;;
esac
[[ "$(uname -s)" == Darwin ]] || die "A native macOS host is required."
: "${HELIX_NOTARY_PROFILE:?Set HELIX_NOTARY_PROFILE to an authorized notarytool keychain profile.}"
: "${HELIX_RELEASE_COMMIT:?Set HELIX_RELEASE_COMMIT to the complete reviewed Git commit hash.}"
[[ "$HELIX_RELEASE_COMMIT" =~ ^[a-f0-9]{40}$ ]] || die "expected a complete Git commit hash"
python="${HELIX_MACOS_PYTHON:-python3}"
command -v "$python" >/dev/null || die "native Python executable missing"
caller=$PWD
cd "$(dirname "${BASH_SOURCE[0]}")/.."
repo=$(pwd -P)
[[ "$(git rev-parse HEAD)" == "$HELIX_RELEASE_COMMIT" ]] || die "HEAD does not match the reviewed commit"
[[ -z "$(git status --porcelain --untracked-files=normal)" ]] || die "build from a clean isolated checkout"
[[ ! -e dist/backend && ! -L dist/backend ]] || die "dist/backend already exists; use a fresh checkout"
[[ -f frontend/node_modules/electron-builder/cli.js ]] || die "run npm ci in frontend first"
"$python" scripts/check_macos_build_host.py --arch "$arch" --require-signing
"$python" -m pip check
[[ "$("$python" -m PyInstaller --version)" == 6.20.0 ]] || die "expected PyInstaller 6.20.0"
"$python" - <<'PY'
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
import re

for line in Path("backend/requirements.lock.txt").read_text(encoding="utf-8").splitlines():
    pin = line.strip()
    if not pin or pin.startswith("#"):
        continue
    match = re.fullmatch(r"([\w.-]+)(?:\[[\w.,-]+\])?==([^\s;]+)(?:\s+#.*)?", pin)
    if not match:
        raise SystemExit(f"Unsupported backend lock line: {pin}")
    name, expected = match.groups()
    try:
        actual = version(name)
    except PackageNotFoundError:
        raise SystemExit(f"Missing pinned backend dependency: {name}=={expected}") from None
    if actual != expected:
        raise SystemExit(f"Expected {name}=={expected}, got {actual}")
PY

# Resolve the parent before creating the leaf. Do not write build receipts,
# images or temporary files into the source checkout.
[[ "$requested_output" = /* ]] || requested_output="$caller/$requested_output"
leaf=$(basename "$requested_output")
[[ "$leaf" != . && "$leaf" != .. ]] || die "expected a new output directory"
output_parent=$(cd "$(dirname "$requested_output")" && pwd -P)
output="$output_parent/$leaf"
case "$output/" in "$repo/"*) die "output must be outside the Git checkout" ;; esac
mkdir "$output"

version=$(node -p 'require("./frontend/package.json").version')
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "expected a stable numeric release version"
{
  printf 'commit=%s\nversion=%s\narchitecture=%s\n' "$HELIX_RELEASE_COMMIT" "$version" "$macho"
  sw_vers
  xcodebuild -version
  "$python" --version
  node --version
  "$python" -m pip list --format=freeze
} > "$output/build-environment.txt"

"$python" scripts/stage_macos_tools.py --arch "$arch"
"$python" -m PyInstaller --distpath "$repo/dist" --workpath "$output/pyinstaller-work" backend.spec
backend="$repo/dist/backend/backend"
[[ "$(xcrun lipo -archs "$backend")" == "$macho" ]] || die "frozen backend has the wrong architecture"
"$python" scripts/smoke_frozen_backend.py --backend "$backend" --tools "$repo/macos-tools/$arch" \
  --log "$output/backend.log" | tee "$output/backend.json"

(
  cd frontend
  npm run build
  node node_modules/electron-builder/cli.js --config electron-builder.yml \
    --mac dmg "--$arch" --publish never "-c.directories.output=$output"
)

dmg="$output/HelixCore-$version-macos-$arch.dmg"
apps=("$output"/mac*/"Helix Core.app")
[[ ${#apps[@]} == 1 && -d "${apps[0]}" && -f "$dmg" ]] || die "expected one app and one signed DMG"
app=${apps[0]}
resources="$app/Contents/Resources"
for exe in "$app/Contents/MacOS/Helix Core" "$resources/backend/backend" "$resources/tools/vina"; do
  [[ "$(xcrun lipo -archs "$exe")" == "$macho" ]] || die "wrong architecture: $exe"
  codesign --verify --strict "$exe"
done
cmp "$repo/macos-tools/$arch/LICENSE.AutoDock-Vina.txt" "$resources/tools/LICENSE.AutoDock-Vina.txt"
codesign --verify --deep --strict "$app"
codesign --verify --strict "$dmg"
codesign -dv --verbose=4 "$app" 2> "$output/app-signature.txt"
codesign -dv --verbose=4 "$dmg" 2> "$output/dmg-signature.txt"
grep -q '^Authority=Developer ID Application:' "$output/app-signature.txt" || die "application is not Developer ID signed"
grep -q '^Authority=Developer ID Application:' "$output/dmg-signature.txt" || die "disk image is not Developer ID signed"
grep -Eq '^CodeDirectory .*flags=.*\(runtime\)' "$output/app-signature.txt" || die "application is missing hardened runtime"

# This is the only outbound submission besides fetching pinned build inputs.
# Require an explicit profile and a successful accepted result before stapling.
xcrun notarytool submit "$dmg" --keychain-profile "$HELIX_NOTARY_PROFILE" --wait --output-format json \
  | tee "$output/notarization.json"
"$python" -c 'import json, sys; sys.exit(json.load(open(sys.argv[1]))["status"] != "Accepted")' "$output/notarization.json"
xcrun stapler staple "$dmg"
xcrun stapler validate "$dmg"
spctl --assess --type open --context context:primary-signature --verbose=2 "$dmg"
(cd "$output" && shasum -a 256 "$(basename "$dmg")" > SHA256SUMS.txt)
printf 'Built and validated disk image: %s\nNative desktop acceptance is still required.\n' "$dmg"
