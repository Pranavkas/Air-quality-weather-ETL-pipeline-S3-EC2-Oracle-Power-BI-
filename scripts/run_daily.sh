#!/usr/bin/env bash
set -euo pipefail
cd /home/ec2-user/aq
source .env
source venv/bin/activate
python -m aqwx.run daily
