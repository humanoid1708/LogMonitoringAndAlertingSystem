# Evaluation on `holdout`

18 injected incidents. Models trained on `data/generated/train.log` (thresholds at the 99.0% quantile of held-out baseline scores, 2-minute persistence). Default strategy: `rules+zscore`.

## Summary

| strategy           |   precision |   recall |    f1 |   incident_recall |   mean_delay_min |   false_alarms_per_day |   root_cause_acc |
|:-------------------|------------:|---------:|------:|------------------:|-----------------:|-----------------------:|-----------------:|
| rules              |       0.817 |    0.353 | 0.493 |             0.611 |             2.27 |                      1 |            1     |
| zscore             |       0.988 |    0.609 | 0.753 |             0.944 |             2.47 |                      1 |            0.941 |
| iforest            |       1     |    0.414 | 0.585 |             0.889 |             3.38 |                      0 |            1     |
| lstm               |       0.86  |    0.579 | 0.692 |             0.944 |             3.94 |                      7 |            0.941 |
| rules+zscore       |       0.888 |    0.688 | 0.775 |             0.944 |             2.12 |                      2 |            0.941 |
| rules+iforest      |       0.872 |    0.538 | 0.665 |             0.944 |             3.24 |                      1 |            1     |
| rules+lstm         |       0.826 |    0.68  | 0.746 |             1     |             3.56 |                      8 |            0.944 |
| rules+zscore+lstm  |       0.829 |    0.711 | 0.765 |             1     |             3.22 |                      9 |            0.944 |
| rules+iforest+lstm |       0.83  |    0.699 | 0.759 |             1     |             3.22 |                      8 |            1     |
| vote2              |       0.939 |    0.462 | 0.62  |             0.889 |             2.75 |                      0 |            0.938 |

Window level = every (minute, service) row is one sample. Incident recall = share of incidents with at least
one flagged row. Delay = minutes from incident start to first flag. False alarms = flagged episodes that
overlap no incident, per day.

## Incident recall by type

| strategy           |   cascade |   error_burst |   latency_drift |   latency_spike |   silence |   traffic_surge |
|:-------------------|----------:|--------------:|----------------:|----------------:|----------:|----------------:|
| rules              |         1 |             1 |            0    |               0 |      1    |            0.67 |
| zscore             |         1 |             1 |            0.67 |               1 |      1    |            1    |
| iforest            |         1 |             1 |            0.67 |               1 |      0.67 |            1    |
| lstm               |         1 |             1 |            1    |               1 |      0.67 |            1    |
| rules+zscore       |         1 |             1 |            0.67 |               1 |      1    |            1    |
| rules+iforest      |         1 |             1 |            0.67 |               1 |      1    |            1    |
| rules+lstm         |         1 |             1 |            1    |               1 |      1    |            1    |
| rules+zscore+lstm  |         1 |             1 |            1    |               1 |      1    |            1    |
| rules+iforest+lstm |         1 |             1 |            1    |               1 |      1    |            1    |
| vote2              |         1 |             1 |            0.33 |               1 |      1    |            1    |

## Incidents (rules+zscore)

| id      | type          | root             | detected   |   delay_min |
|:--------|:--------------|:-----------------|:-----------|------------:|
| INC-001 | error_burst   | PaymentService   | True       |           1 |
| INC-002 | cascade       | InventoryService | True       |           1 |
| INC-003 | silence       | OrderService     | True       |           2 |
| INC-004 | latency_drift | AuthService      | True       |          10 |
| INC-005 | traffic_surge | InventoryService | True       |           1 |
| INC-006 | latency_drift | InventoryService | True       |           7 |
| INC-007 | silence       | OrderService     | True       |           1 |
| INC-008 | cascade       | InventoryService | True       |           1 |
| INC-009 | latency_drift | DatabaseClient   | False      |         nan |
| INC-010 | latency_spike | AuthService      | True       |           1 |
| INC-011 | error_burst   | PaymentService   | True       |           3 |
| INC-012 | traffic_surge | OrderService     | True       |           1 |
| INC-013 | latency_spike | PaymentService   | True       |           1 |
| INC-014 | latency_spike | PaymentService   | True       |           1 |
| INC-015 | error_burst   | OrderService     | True       |           1 |
| INC-016 | silence       | PaymentService   | True       |           1 |
| INC-017 | cascade       | InventoryService | True       |           2 |
| INC-018 | traffic_surge | AuthService      | True       |           1 |