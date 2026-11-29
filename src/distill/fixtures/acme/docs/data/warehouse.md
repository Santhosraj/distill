---
title: Where finance data lives
date: 2026-01-20
author: Lee Chen, Data
---
# Finance data in the warehouse

ARR lives in BigQuery in the table `finance.arr_monthly`, column `arr_usd`. Always filter `is_test = false`; test accounts are included otherwise.

Churn is computed in `finance.churn_monthly` and is refreshed on the 2nd of every month.
