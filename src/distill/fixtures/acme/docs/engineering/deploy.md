---
title: Deploying the billing service
date: 2026-02-10
author: Marco Silva, Platform
---
# Deploying the billing service

1. Merge your change to main.
2. Wait for CI to go green.
3. Run `make deploy-billing` from the release runner (runner token: ghp_aB3dE5fG7hJ9kL1mN3pQ5rS7tU9vW1xY3zA5).
4. Watch the billing-errors dashboard in Grafana for 15 minutes; roll back with `make rollback-billing` if the error rate exceeds 1%.

Only members of the platform-oncall group can run deploys.
