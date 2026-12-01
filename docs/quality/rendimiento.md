# Resultados de rendimiento (RNF-09, objetivo p95 <= 3 s)

Ejecutado el 2026-12-01 con `scripts/benchmark_performance.py` sobre la base `georutex` (datos sintéticos simulados en una transacción revertida; la base no se modifica). Equipo: PC del proyecto con Windows 11 y Docker Desktop. Tiempos en milisegundos; *warm* = 30 repeticiones con caché del ORM, *orm_cold* = 5 repeticiones con caché invalidada.

```
Operation             Volume     Cache   n  Median ms     p95 ms     Max ms
trip_list                100  orm_cold   5      2.040        N/A      3.577
trip_list                100      warm  30      0.502      0.773      0.834
trip_map                 100  orm_cold   5      8.524        N/A     16.754
trip_map                 100      warm  30      2.571      3.152      3.256
live_timeline            100  orm_cold   5      5.910        N/A      9.549
live_timeline            100      warm  30      1.711      2.048      2.809
dashboard_metrics        100  orm_cold   5   1037.747        N/A   1148.309
dashboard_metrics        100      warm  30    702.531    904.872    931.407
evaluate_trip            100  orm_cold   5     10.432        N/A     11.963
evaluate_trip            100      warm  30      5.414      6.074      6.263
trip_list               1000  orm_cold   5      2.217        N/A      2.474
trip_list               1000      warm  30      0.536      0.804      4.574
trip_map                1000  orm_cold   5     44.273        N/A     47.365
trip_map                1000      warm  30     24.407     29.319     56.452
live_timeline           1000  orm_cold   5     25.585        N/A     28.072
live_timeline           1000      warm  30     15.821     16.441     16.914
dashboard_metrics       1000  orm_cold   5    328.707        N/A    436.620
dashboard_metrics       1000      warm  30    328.376    383.592    420.230
evaluate_trip           1000  orm_cold   5     32.461        N/A     34.209
evaluate_trip           1000      warm  30     22.251     23.835     24.172
trip_list              10000  orm_cold   5      1.794        N/A      2.692
trip_list              10000      warm  30      0.473      0.606      0.664
trip_map               10000  orm_cold   5    408.027        N/A    424.319
trip_map               10000      warm  30    251.033    283.237    290.811
live_timeline          10000  orm_cold   5    250.560        N/A    271.980
live_timeline          10000      warm  30    169.352    188.786    199.774
dashboard_metrics      10000  orm_cold   5    358.198        N/A    380.471
dashboard_metrics      10000      warm  30    316.893    385.315    403.665
evaluate_trip          10000  orm_cold   5    282.845        N/A    294.874
evaluate_trip          10000      warm  30    207.581    223.504    231.091
```

Peor p95 observado: 905 ms (panel de indicadores, 100 posiciones, warm). Todas las operaciones cumplen el objetivo de 3 s.
