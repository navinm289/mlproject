# Optimize Scala Spark PGP Decryption Performance

Act as a senior Spark performance engineer and cryptography specialist. Review my existing codebase and optimize the PGP encryption and decryption implementation for large-scale distributed processing on AWS EKS.

## Current workload

- Spark running on AWS EKS.
- Encryption and decryption implemented in Scala.
- Data volume: 700 million records.
- Seven sensitive columns encrypted using public-key-based encryption.
- Proposed architecture: combine seven sensitive columns into a single encrypted payload per record.
- Observed encryption time: approximately 0.8 ms.
- Observed decryption time: approximately 8 ms.
- Current compute allocation: approximately 3,500 Spark cores.
- Source and destination involve Snowflake.
- Target SLA: 30 minutes for end-to-end processing.

## 1. Root cause analysis

Review the complete execution flow and identify performance bottlenecks, specifically:

- Repeated private-key loading, parsing and unlocking.
- Repeated public-key loading and parsing.
- Unnecessary cryptographic provider initialization.
- Repeated creation of cryptographic objects.
- Inefficient Bouncy Castle usage, if applicable.
- RSA private-key operation overhead.
- Base64 encoding and decoding overhead.
- Unnecessary compression and decompression.
- Excessive object creation and garbage collection.
- Scala UDF overhead.
- Serialization and deserialization overhead.
- Unnecessary Spark shuffles and repartitioning.
- Snowflake connector read and write bottlenecks.
- Kubernetes CPU throttling and executor resource utilization.

Identify the exact classes, methods and lines responsible for each bottleneck.

## 2. Code optimization

Evaluate and implement appropriate optimizations:

- Initialize cryptographic providers once per executor JVM.
- Load, parse and unlock keys once per partition or securely reuse them within an executor where thread safety permits.
- Evaluate Scala UDF versus mapPartitions.
- Reuse cryptographic objects wherever supported and thread-safe.
- Minimize unnecessary byte-array copies, string conversions and object allocations.
- Evaluate faster compatible cryptographic providers.
- Optimize encrypted payload parsing.
- Avoid unnecessary Spark transformations and shuffles.
- Evaluate combining seven sensitive columns into one structured encrypted payload and extracting the individual columns after decryption.

Preserve existing framework functionality and backward compatibility. Any change to the encrypted data format must be isolated as an optional implementation.

## 3. Performance benchmarking

Create a reproducible benchmarking framework that measures:

- Encryption CPU time per payload.
- Decryption CPU time per payload.
- Wall-clock time per payload.
- Private-key initialization time.
- RSA session-key recovery time, where measurable.
- Symmetric decryption time.
- Payload parsing and integrity verification time.
- Records processed per core per second.
- CPU utilization and garbage collection overhead.
- Snowflake read and write throughput.

Perform JVM warm-up before collecting measurements.

Benchmark the existing and optimized implementations using representative payloads and the actual production key algorithm and key size.

Test both independently encrypted columns and a single combined encrypted payload.

## 4. Spark and EKS resource optimization

Based on measured performance, recommend the optimal:

- Executor instances.
- Executor cores.
- Executor memory.
- Executor memory overhead.
- Driver configuration.
- Input and shuffle partitions.
- Kubernetes CPU requests and limits.
- EC2 instance families.
- Dynamic allocation settings.
- JVM and garbage collection settings.

Evaluate configurations with 400, 600, 800, 1,000, 1,500 and 3,500 cores where infrastructure permits.

Calculate the minimum compute required to process 700 million records within 30 minutes, including Snowflake I/O, infrastructure startup and execution overhead.

## 5. Security requirements

- Do not compromise encryption strength.
- Do not bypass integrity verification.
- Do not reuse session keys, IVs or nonces in unsafe ways.
- Do not expose private keys or passphrases in logs, Spark configurations or serialized closures.
- Preserve compatibility with existing encrypted data.
- Do not introduce unapproved cryptographic dependencies.
- Maintain thread safety across concurrent Spark tasks.
- Do not send sensitive data or keys outside the approved environment.

## 6. Expected deliverables

Provide:

1. Detailed root cause analysis.
2. Existing versus optimized code comparison.
3. Optimized Scala implementation.
4. Unit and integration tests.
5. Reproducible benchmark code and measured results.
6. Before-and-after performance comparison.
7. Recommended Spark and EKS configurations.
8. Estimated runtime and infrastructure requirements for 700 million records.
9. Security and backward compatibility assessment.
10. Remaining bottlenecks and recommendations.

## Success criteria

- Investigate whether decryption can be reduced from 8 ms to below 1 ms per combined payload without compromising security.
- Achieve the 30-minute SLA with the lowest sustainable compute allocation.
- Target fewer than 800 cores if benchmark results support it.
- Maintain complete data accuracy and cryptographic integrity.

Do not make assumptions about performance improvements. Validate them through benchmarks. Clearly distinguish measured results from projected results.

Start by analyzing the existing codebase and identifying bottlenecks before implementing changes. Work in a separate branch and do not merge changes or deploy to production without approval.
