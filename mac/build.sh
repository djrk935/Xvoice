#!/bin/bash
# ./build.sh       generate the project, build Release, copy the app to build/Voice Studio.app
# ./build.sh test  generate the project and run the unit tests
set -euo pipefail
cd "$(dirname "$0")"
xcodegen generate --quiet

if [[ "${1:-}" == "test" ]]; then
  rm -rf build/TestResults.xcresult
  xcodebuild test -project VoiceStudio.xcodeproj -scheme VoiceStudio \
    -destination 'platform=macOS,arch=arm64' -derivedDataPath build/DerivedDataTests \
    -resultBundlePath build/TestResults.xcresult -quiet
  xcrun xcresulttool get test-results summary --path build/TestResults.xcresult \
    | grep -m 3 -E '"(passedTests|failedTests|skippedTests)"'
  exit
fi

xcodebuild build -project VoiceStudio.xcodeproj -scheme VoiceStudio -configuration Release \
  -destination 'platform=macOS,arch=arm64' -derivedDataPath build/DerivedData -quiet
rm -rf "build/Voice Studio.app"
ditto "build/DerivedData/Build/Products/Release/Voice Studio.app" "build/Voice Studio.app"
echo "Built build/Voice Studio.app"
