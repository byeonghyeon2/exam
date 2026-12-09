#!/bin/bash
# Read-only production export. Does not deploy, restart services or change DB rows.
set -Eeuo pipefail
[[ $EUID -eq 0 && $# -eq 0 ]] || { echo 'Run with sudo, without arguments.' >&2; exit 77; }
bundle=/home/bhadmin/exam-recovery-fix-20261208
destination=/home/bhadmin/exam-gpt-request-DEA-C01-20261209.md
[[ ! -e $destination && ! -L $destination ]] || { echo 'Output already exists; preserve it and choose a new export path.' >&2; exit 1; }
for file in explanation_bundle.py explanation-bundle-prompt.txt; do
    [[ -f $bundle/$file && ! -L $bundle/$file ]]
done
task_dir=$(mktemp -d /var/tmp/exam-gpt-export.XXXXXX)
install -o root -g root -m 0644 "$bundle/explanation_bundle.py" "$task_dir/explanation_bundle.py"
install -o root -g root -m 0644 "$bundle/explanation-bundle-prompt.txt" "$task_dir/prompt.txt"
install -d -o exam -g exam -m 0700 "$task_dir/output"
chmod 0755 "$task_dir"
systemd-run --wait --collect --pipe \
    --uid=exam --gid=exam --property=UMask=0077 \
    --property=EnvironmentFile=/etc/exam/backend.env \
    --setenv=PYTHONPATH=/opt/apps/exam-current/backend \
    --working-directory=/opt/apps/exam-current/backend \
    /opt/apps/exam-current/backend/.venv/bin/python "$task_dir/explanation_bundle.py" export \
    --certification DEA-C01 --prompt "$task_dir/prompt.txt" \
    --output "$task_dir/output/request.md"
# Only the question export is made readable; no environment or credentials are copied.
chmod 0755 "$task_dir/output"
chmod 0644 "$task_dir/output/request.md"
runuser -u bhadmin -- cp --no-clobber "$task_dir/output/request.md" "$destination"
echo "READY: $destination"
echo "Retained audit workspace: $task_dir"
