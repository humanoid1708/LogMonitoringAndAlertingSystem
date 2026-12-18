# Evaluation on `val`

18 injected incidents. Models trained on `data/generated/train.log` (thresholds at the 99.0% quantile of held-out baseline scores, 2-minute persistence). Default strategy: `rules+zscore`.

## Summary

| strategy           |   precision |   recall |    f1 |   incident_recall |   mean_delay_min |   false_alarms_per_day |   root_cause_acc |
|:-------------------|------------:|---------:|------:|------------------:|-----------------:|-----------------------:|-----------------:|
| rules              |       0.788 |    0.325 | 0.46  |             0.667 |             1.75 |                      1 |                1 |
| zscore             |       1     |    0.762 | 0.865 |             1     |             2.11 |                      0 |                1 |
| iforest            |       0.985 |    0.537 | 0.695 |             0.944 |             2.71 |                      2 |                1 |
| lstm               |       0.804 |    0.717 | 0.758 |             1     |             2.39 |                      8 |                1 |
| rules+zscore       |       0.902 |    0.808 | 0.853 |             1     |             2    |                      1 |                1 |
| rules+iforest      |       0.865 |    0.617 | 0.72  |             0.944 |             2.59 |                      3 |                1 |
| rules+lstm         |       0.775 |    0.787 | 0.781 |             1     |             2.11 |                      7 |                1 |
| rules+zscore+lstm  |       0.779 |    0.808 | 0.793 |             1     |             2    |                      7 |                1 |
| rules+iforest+lstm |       0.774 |    0.8   | 0.787 |             1     |             2    |                      8 |                1 |
| vote2              |       0.938 |    0.567 | 0.706 |             0.944 |             2.82 |                      2 |                1 |

Window level = every (minute, service) row is one sample. Incident recall = share of incidents with at least
one flagged row. Delay = minutes from incident start to first flag. False alarms = flagged episodes that
overlap no incident, per day.

## Incident recall by type

| strategy           |   cascade |   error_burst |   latency_drift |   latency_spike |   silence |   traffic_surge |
|:-------------------|----------:|--------------:|----------------:|----------------:|----------:|----------------:|
| rules              |         1 |             1 |               0 |            0    |         1 |               1 |
| zscore             |         1 |             1 |               1 |            1    |         1 |               1 |
| iforest            |         1 |             1 |               1 |            0.67 |         1 |               1 |
| lstm               |         1 |             1 |               1 |            1    |         1 |               1 |
| rules+zscore       |         1 |             1 |               1 |            1    |         1 |               1 |
| rules+iforest      |         1 |             1 |               1 |            0.67 |         1 |               1 |
| rules+lstm         |         1 |             1 |               1 |            1    |         1 |               1 |
| rules+zscore+lstm  |         1 |             1 |               1 |            1    |         1 |               1 |
| rules+iforest+lstm |         1 |             1 |               1 |            1    |         1 |               1 |
| vote2              |         1 |             1 |               1 |            0.67 |         1 |               1 |

## Incidents (rules+zscore)

| id      | type          | root              | detected   |   delay_min |
|:--------|:--------------|:------------------|:-----------|------------:|
| INC-001 | latency_drift | OrderService      | True       |           6 |
| INC-002 | error_burst   | PaymentService    | True       |           3 |
| INC-003 | error_burst   | DatabaseClient    | True       |           1 |
| INC-004 | silence       | GatewayController | True       |           1 |
| INC-005 | cascade       | PaymentService    | True       |           1 |
| INC-006 | latency_spike | InventoryService  | True       |           0 |
| INC-007 | silence       | GatewayController | True       |           1 |
| INC-008 | error_burst   | OrderService      | True       |           1 |
| INC-009 | cascade       | PaymentService    | True       |           1 |
| INC-010 | latency_drift | OrderService      | True       |           8 |
| INC-011 | traffic_surge | DatabaseClient    | True       |           1 |
| INC-012 | traffic_surge | InventoryService  | True       |           2 |
| INC-013 | latency_spike | InventoryService  | True       |           1 |
| INC-014 | latency_drift | OrderService      | True       |           6 |
| INC-015 | latency_spike | AuthService       | True       |           1 |
| INC-016 | cascade       | InventoryService  | True       |           0 |
| INC-017 | silence       | OrderService      | True       |           1 |
| INC-018 | traffic_surge | OrderService      | True       |           1 |