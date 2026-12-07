#!/usr/bin/env bash
# 把 QQ 助手挂到容器/机器的 supervisor 上，进程挂了自动拉起、开机自动跑。
# 需要 root（sudo）。没有 supervisor 时退回 keepalive.sh。
set -euo pipefail
DIR="$(cd "$(dirname "$0")/.." && pwd)"
CONF=/opt/gem/supervisord/supervisord.qq-ai-assistant.conf
if [ ! -d /opt/gem/supervisord ]; then
  echo "没有 /opt/gem/supervisord，改用 nohup scripts/keepalive.sh &"
  exit 0
fi
sudo tee "$CONF" >/dev/null <<CONFEOF
[program:qq-ai-assistant]
command=/bin/bash -c 'cd $DIR && exec bash scripts/keepalive.sh'
user=$(id -un)
autostart=true
autorestart=true
startsecs=3
stopasgroup=true
killasgroup=true
priority=500
environment=HOME="$HOME",PATH="/opt/python3.12/bin:/usr/local/bin:/usr/bin:/bin",HTTP_PROXY="",HTTPS_PROXY="",ALL_PROXY="",http_proxy="",https_proxy="",all_proxy="",NO_PROXY="*"
stdout_logfile=$DIR/data/logs/supervisor.log
redirect_stderr=true
CONFEOF
sudo supervisorctl reread
sudo supervisorctl update
sudo supervisorctl restart qq-ai-assistant || sudo supervisorctl start qq-ai-assistant
sudo supervisorctl status qq-ai-assistant
