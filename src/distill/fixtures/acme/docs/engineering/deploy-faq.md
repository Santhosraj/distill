---
title: Platform FAQ
date: 2026-02-20
author: Marco Silva, Platform
---
# Platform FAQ

**How do I deploy billing?** Merge to main, wait for CI to go green, run `make deploy-billing` from the release runner, then watch the billing-errors dashboard for 15 minutes and roll back with `make rollback-billing` if errors exceed 1%.

**Who is on call?** The platform on-call rotation changes every Monday at 10:00 UTC. Check PagerDuty for the current primary.
