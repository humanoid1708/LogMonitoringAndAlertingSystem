# Evaluation on `test`

18 injected incidents. Models trained on `data/generated/train.log` (thresholds at the 99.0% quantile of held-out baseline scores, 2-minute persistence). Default strategy: `rules+zscore`.

## Summary

| strategy           |   precision |   recall |    f1 |   incident_recall |   mean_delay_min |   false_alarms_per_day |   root_cause_acc |
|:-------------------|------------:|---------:|------:|------------------:|-----------------:|-----------------------:|-----------------:|
| rules              |       0.723 |    0.398 | 0.514 |             0.611 |             1.64 |                      1 |                1 |
| zscore             |       0.972 |    0.746 | 0.844 |             0.889 |             2.06 |                      4 |                1 |
| iforest            |       0.97  |    0.551 | 0.703 |             0.667 |             2.33 |                      3 |                1 |
| lstm               |       0.792 |    0.742 | 0.766 |             0.889 |             2.38 |                      7 |                1 |
| rules+zscore       |       0.828 |    0.818 | 0.823 |             1     |             1.89 |                      4 |                1 |
| rules+iforest      |       0.795 |    0.64  | 0.709 |             0.833 |             2.07 |                      3 |                1 |
| rules+lstm         |       0.743 |    0.797 | 0.769 |             1     |             2.17 |                      8 |                1 |
| rules+zscore+lstm  |       0.739 |    0.818 | 0.777 |             1     |             1.89 |                     11 |                1 |
| rules+iforest+lstm |       0.737 |    0.797 | 0.766 |             1     |             2.17 |                     10 |                1 |
| vote2              |       0.879 |    0.585 | 0.702 |             0.722 |             2.31 |                      1 |                1 |

Window level = every (minute, service) row is one sample. Incident recall = share of incidents with at least
one flagged row. Delay = minutes from incident start to first flag. False alarms = flagged episodes that
overlap no incident, per day.

## Incident recall by type

| strategy           |   cascade |   error_burst |   latency_drift |   latency_spike |   silence |   traffic_surge |
|:-------------------|----------:|--------------:|----------------:|----------------:|----------:|----------------:|
| rules              |         1 |             1 |            0    |            0    |      1    |            0.67 |
| zscore             |         1 |             1 |            1    |            1    |      0.33 |            1    |
| iforest            |         1 |             1 |            0.67 |            0.67 |      0.33 |            0.33 |
| lstm               |         1 |             1 |            1    |            1    |      0.33 |            1    |
| rules+zscore       |         1 |             1 |            1    |            1    |      1    |            1    |
| rules+iforest      |         1 |             1 |            0.67 |            0.67 |      1    |            0.67 |
| rules+lstm         |         1 |             1 |            1    |            1    |      1    |            1    |
| rules+zscore+lstm  |         1 |             1 |            1    |            1    |      1    |            1    |
| rules+iforest+lstm |         1 |             1 |            1    |            1    |      1    |            1    |
| vote2              |         1 |             1 |            0.67 |            0.67 |      0.33 |            0.67 |

## Incidents (rules+zscore)

| id      | type          | root              | detected   |   delay_min |
|:--------|:--------------|:------------------|:-----------|------------:|
| INC-001 | traffic_surge | GatewayController | True       |           1 |
| INC-002 | silence       | InventoryService  | True       |           2 |
| INC-003 | silence       | PaymentService    | True       |           2 |
| INC-004 | latency_drift | OrderService      | True       |           9 |
| INC-005 | latency_spike | AuthService       | True       |           1 |
| INC-006 | latency_spike | AuthService       | True       |           1 |
| INC-007 | error_burst   | GatewayController | True       |           0 |
| INC-008 | silence       | GatewayController | True       |           1 |
| INC-009 | latency_drift | InventoryService  | True       |           6 |
| INC-010 | cascade       | DatabaseClient    | True       |           1 |
| INC-011 | error_burst   | AuthService       | True       |           0 |
| INC-012 | traffic_surge | OrderService      | True       |           1 |
| INC-013 | cascade       | InventoryService  | True       |           1 |
| INC-014 | latency_drift | GatewayController | True       |           3 |
| INC-015 | cascade       | PaymentService    | True       |           1 |
| INC-016 | latency_spike | GatewayController | True       |           1 |
| INC-017 | error_burst   | InventoryService  | True       |           2 |
| INC-018 | traffic_surge | PaymentService    | True       |           1 |