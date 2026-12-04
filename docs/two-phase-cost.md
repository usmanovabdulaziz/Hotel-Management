# What two-phase commit costs


| Run | One after the other (median) | Two-phase commit (median) | Two-phase adds |
|-----|------------------------------|---------------------------|----------------|
| 1   | 7.0 ms                       | 17.0 ms                   | 10.0 ms        |
| 2   | 6.9 ms                       | 15.8 ms                   | 8.9 ms         |
| 3   | 6.9 ms                       | 16.2 ms                   | 9.3 ms         |
