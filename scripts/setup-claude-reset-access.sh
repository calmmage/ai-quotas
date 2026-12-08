#!/bin/bash
# Show the exact launcher used by the installed sampler for the user's macOS approval.
set -euo pipefail
plist="$HOME/Library/LaunchAgents/com.calmmage.ai-quotas-sample.plist"
launcher=$(/usr/libexec/PlistBuddy -c 'Print :ProgramArguments:0' "$plist")
launcher=$(realpath "$launcher")
open -R "$launcher"
open 'x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension?Privacy_Accessibility'
echo "In Accessibility, add and enable the selected executable: $launcher"
echo "Then choose Check Now on the Claude reset card."
