# AWS Data Engineering Architecture and Private Networking
_Last updated: 2026-10-29 (America/Chicago)_

> **Living learning notes.** This guide connects AWS accounts, IAM, S3, EKS, VPCs, PrivateLink, allowlists, EFS, Amazon MWAA (managed Airflow), Lambda, and event-driven processing. Extend existing sections or append new ones as more topics are covered. Examples are illustrative; use an isolated sandbox.

## 1. The big picture

An enterprise data platform typically separates **storage**, **compute**, **orchestration**, **networking**, and **authorization**. The services below play different roles:

| Component | Role in the architecture | Typical example |
| --- | --- | --- |
| AWS account | Ownership, administration, security and billing boundary | Dev, test and production accounts |
| IAM role and policies | Identity and permissions: what can a workload do? | EKS application can read only designated S3 prefixes |
| Amazon S3 | Durable object storage | Raw files, processed results, Airflow DAG files |
| Amazon VPC | Isolated virtual network | Private subnets containing EKS workers |
| Amazon EKS | Managed Kubernetes control plane for container applications | Python/PySpark processing pods |
| S3 gateway VPC endpoint | Private route from workloads in a VPC to regional S3 | EKS -> S3 without NAT |
| S3 interface endpoint (PrivateLink) | Private-IP interface endpoint to S3 | On-premises Spark -> Direct Connect -> endpoint -> S3 |
| Network allowlist | Firewall, security-group or service-policy restrictions | HTTPS from approved source range |
| Amazon EFS | Shared elastic network file system | Persistent shared files mounted by pods |
| Amazon MWAA | Managed Apache Airflow orchestration | DAG validates, processes and monitors a file |
| AWS Lambda | Short event-driven function | Validate event metadata and trigger a DAG |
| EventBridge | Filter and route events | Only create events under a specific S3 key prefix |

### High-level reference architecture

```mermaid
flowchart TB
    Upload["Upstream file upload"] --> Raw[("S3 raw/landing bucket")]
    Raw -->|"Object Created events"| EB["Amazon EventBridge"]
    EB --> Lambda["Lambda: parse event and trigger DAG"]
    Lambda --> MWAA["Amazon MWAA / Airflow"]
    Dags[("S3 bucket for MWAA DAGs")] -.-> MWAA

    subgraph VPC["VPC: private networking"]
      EKS["EKS processing pod"]
      Route["Private subnet route table"]
      Endpoint["S3 gateway VPC endpoint"]
      EFS[("EFS file system + mount targets")]
      EKS --> Route --> Endpoint
      EKS <--> EFS
    end

    MWAA -->|"Submit and monitor workload"| EKS
    Endpoint -->|"Read input"| Raw
    Endpoint -->|"Write output"| Done[("S3 processed bucket")]
    IAM["IAM roles / policies"] -.-> Lambda
    IAM -.-> MWAA
    IAM -.-> EKS
```

The diagram is logical, not a literal map of AWS service placement. S3, IAM and EventBridge are not hosted inside your VPC. Lambda can operate outside your VPC or be VPC-attached when necessary; MWAA requires VPC network configuration.

### Example end-to-end event

1. A producer uploads `s3://example-raw/customer/2026-10-19/customer.csv`.
2. S3 emits an object-created event to EventBridge (after S3 EventBridge delivery is enabled).
3. An EventBridge rule filters for the raw bucket and the `customer/` prefix and invokes Lambda.
4. Lambda reads the bucket/key, validates the event, and invokes the authorized MWAA API to create a DAG run with a unique, meaningful run ID and configuration (`bucket`, `key`).
5. MWAA orchestrates checks, starts a workload in EKS, monitors its result, and retries failed tasks according to DAG policy.
6. The EKS pod assumes an IAM role (e.g., via EKS Pod Identity or IAM Roles for Service Accounts) and reads/writes S3 over HTTPS through a gateway endpoint.
7. If the application needs shared mounted files, pods use EFS; Airflow completes and records logs/metrics.

**Important:** the S3 event that invokes Lambda is a different flow from the later S3 read/write path used by EKS. Avoid confusing event delivery with data-plane connectivity. S3 notifications are typically at-least-once and can be duplicated or delivered out of order. Use idempotent processing and, when needed, an intermediary queue (SQS) or durable state.

## 2. AWS accounts and IAM roles

- **AWS account:** owner of resources and a boundary for billing and policy administration. Organizations may impose service-control policies (SCPs).
- **IAM policy:** JSON specifying allowed/denied API actions on resources, optionally conditioned on context.
- **IAM role:** assumable identity for EC2, EKS pods, Lambda, MWAA or another principal. Workloads should use short-lived role credentials, not embedded access keys.
- **IAM authorization vs networking:** a successful TCP/HTTPS connection does not imply `s3:GetObject` is allowed. Conversely, an IAM Allow does not create a route to S3.
- EKS pod permissions should be scoped by bucket and key prefix and use EKS Pod Identity or IRSA as appropriate.

Sample **identity-based** read-only policy (attach to an approved workload role):

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["s3:ListBucket"],
      "Resource": "arn:aws:s3:::example-raw",
      "Condition": {"StringLike": {"s3:prefix": ["customer/*"]}}
    },
    {
      "Effect": "Allow",
      "Action": ["s3:GetObject"],
      "Resource": "arn:aws:s3:::example-raw/customer/*"
    }
  ]
}
```

Actual permissions may also involve bucket policies, endpoint policies, KMS policies, permissions boundaries and SCPs. A relevant explicit Deny defeats an Allow.

## 3. Virtual Private Cloud fundamentals

A **VPC** is a logically isolated network within an AWS Region. Configure its CIDR, subnets in Availability Zones, route tables, security groups and network ACLs. Example (documentation IPs are invented):

| Item | Example | Purpose |
| --- | --- | --- |
| VPC | `10.0.0.0/16` | Overall address space |
| Public subnet | `10.0.1.0/24` | Possible NAT gateway or public load balancer |
| Private subnet | `10.0.11.0/24` | EKS workers and pods |
| Pod IP | `10.0.11.45` | Example workload address |
| NAT public IP | `198.51.100.25` | Example public egress address (documentation range) |
| S3 URL | `s3.<region>.amazonaws.com` | Regional S3 service DNS name |

A /24 is 256 IPv4 addresses, of which AWS reserves 5 for each VPC subnet. A /16 covers 65,536 IPv4 addresses in that CIDR range.

- A **public subnet** has a route to an Internet Gateway; individual resources also need suitable addressing and security rules for internet access.
- A **private subnet** has no direct route to an Internet Gateway. It may access external services through NAT, VPC endpoints, VPN or Direct Connect, depending on architecture.
- **Route tables** choose forwarding paths for destination ranges (more-specific routes generally win; AWS has rules for particular route priorities).
- **Security groups** are stateful traffic filters on ENIs; **network ACLs** are subnet-level stateless filters.
- **DNS resolution** determines the destination addresses; **routing** determines how packets travel to those addresses.

## 4. Two ways an EKS pod reaches S3

### A. Without an S3 endpoint (using NAT)

```text
EKS pod (private subnet)
   -> subnet route table: 0.0.0.0/0 -> NAT gateway (public subnet)
   -> Internet Gateway -> public S3 service endpoint
```

The pod has a private address. The NAT gateway translates outbound source addressing. S3 sees the public-facing egress address for requests via the public endpoint, not necessarily the pod's private address. NAT adds operating/data processing costs. An HTTPS request is encrypted; traversing an Internet Gateway does not mean plaintext transmission.

### B. With an S3 **gateway** VPC endpoint

```text
EKS pod (private subnet)
   -> subnet route table: AWS-managed S3 prefix list -> gateway endpoint
   -> Amazon S3 (AWS network)
```

The pod generally uses the same normal `boto3`/AWS CLI regional S3 hostname. For a **gateway** endpoint, S3 hostnames can still resolve to public service IPs: the specialized route sends traffic to the endpoint, not to the NAT gateway.

Example private route table **before**:

| Destination | Target |
| --- | --- |
| `10.0.0.0/16` | `local` |
| `0.0.0.0/0` | `nat-...` |

**After** associating the private route table with the S3 gateway endpoint:

| Destination | Target |
| --- | --- |
| `10.0.0.0/16` | `local` |
| S3 managed prefix list `pl-...` | `vpce-...` |
| `0.0.0.0/0` | `nat-...` |

The prefix list is maintained by AWS. The gateway endpoint itself has no additional hourly or data-processing charge; other services and data transfer may still be charged. Gateway endpoints do **not** have dedicated ENI private addresses or security groups.

Example application code, unchanged after creating the gateway endpoint:

```python
import boto3

s3 = boto3.client("s3")
response = s3.get_object(
    Bucket="example-raw",
    Key="customer/2026-10-19/customer.csv",
)
body = response["Body"].read()
```

## 5. Gateway endpoints versus interface endpoints / PrivateLink

| Characteristic | S3 Gateway VPC endpoint | S3 Interface VPC endpoint |
| --- | --- | --- |
| Technology | Gateway | AWS PrivateLink |
| Principal forwarding mechanism | Prefix-list route in a VPC route table | DNS resolution to private endpoint ENIs |
| Private endpoint IP addresses | No | Yes |
| Endpoint security group | No | Yes |
| Directly reachable from same VPC | Yes | Yes |
| Private on-premises access through VPN/DX | **No** (gateway is not transitive) | **Yes**, with proper DNS/routing |
| Endpoint charges | No additional gateway usage charge | Hourly plus processing |
| Frequent use | In-VPC EKS / EC2 -> S3 | On-premises / complex hybrid -> S3 |

**Important:** PrivateLink does not create a VPN or Direct Connect link, configure DNS resolvers, or automatically authorize S3 access. It exposes a specific supported AWS service privately through endpoint network interfaces. Also, an S3 gateway endpoint is not usable transitively over Transit Gateway, peering, VPN or Direct Connect.

Hybrid example:

```text
On-premises Spark / OpenShift (10.20.5.25)
  -> corporate network and firewall
  -> Direct Connect or site-to-site VPN
  -> VPC subnet route / private connectivity
  -> S3 interface endpoint ENI (e.g., 10.0.21.50:443)
  -> Amazon S3
```

The endpoint has its own security group, and the on-premises network must have routes and DNS resolution to its private address. Endpoint-specific hostnames or configured private DNS may be necessary. Check the relevant S3 PrivateLink DNS behavior carefully for hybrid deployments.

## 6. Whitelisting / allowlisting: what might a network team mean?

An **allowlist** permits specified sources, networks, endpoints or principals. Not all allowlists operate at the same layer.

| Layer | Allowlist example | Enforced by |
| --- | --- | --- |
| Network ingress | TCP 443 from `10.20.5.25/32` | Interface endpoint security group |
| Network egress | HTTPS to an approved AWS-managed S3 prefix list | Pod/node security group |
| Corporate egress | Approved public proxy/NAT IP `198.51.100.25` | Corporate firewall, proxy, or destination control |
| S3 network origin | Requests must use `vpce-EXAMPLE` | S3 bucket policy (`aws:SourceVpce`) |
| Identity | Workload role may read `customer/*` | IAM role policy |

Common S3 IAM request-context keys:

- `aws:SourceIp` – public source IP context for requests to the public service endpoint; not appropriate to rely on for requests flowing via VPC endpoints.
- `aws:VpcSourceIp` – private source IP when applicable to VPC endpoint requests. Pair with `aws:SourceVpc` or `aws:SourceVpce` because private CIDRs can overlap.
- `aws:SourceVpc` – VPC associated with the endpoint used.
- `aws:SourceVpce` – particular VPC endpoint used.

### Bucket-policy demonstration (use only in a lab)

This *explicit Deny* blocks access unless requests enter through the specified endpoint. It is **not** an IAM Allow. It can lock out your console access or interfere with AWS service integrations; production use requires appropriate exceptions for AWS service principals and other supported access paths.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "DenyOutsideApprovedVpce",
      "Effect": "Deny",
      "Principal": "*",
      "Action": "s3:*",
      "Resource": [
        "arn:aws:s3:::example-raw",
        "arn:aws:s3:::example-raw/*"
      ],
      "Condition": {
        "StringNotEquals": {
          "aws:SourceVpce": "vpce-EXAMPLE"
        }
      }
    }
  ]
}
```

| Request path | Outcome under above Deny |
| --- | --- |
| EKS request through approved endpoint | Not blocked by this Deny; IAM/other rules still apply |
| Through a different VPC endpoint | Denied |
| Laptop or NAT over public S3 endpoint | Denied |
| Console access not using endpoint | Denied unless suitable exception |

Security groups for **interface** endpoints can allow inbound TCP/443 from a specific on-premises source CIDR. **Gateway** endpoints have no SG: subnet routing, workload outbound SG, endpoint policy, IAM and bucket policy are the controls to examine. An EKS pod's apparent outbound source IP may be translated to its node IP, depending on the CNI networking mode and destination.

## 7. Corporate proxy versus VPC endpoint

A proxy may be a forward intermediary:

```text
On-premises Spark -> corporate proxy -> public S3 API endpoint
```

In that setup, public-facing services often see the proxy's egress IP, not the original on-premises private source address. Proxy allowlists may target specific S3 domain names, S3 IP ranges or other corporate policies. `aws:SourceVpce` does not match requests that reach the public service endpoint through a proxy. By contrast, S3 interface endpoints require private transport and matching endpoint-aware DNS/routing configuration.

A successful `curl` to a proxy proves only certain connectivity; it does **not** independently prove that Spark can access a private S3 endpoint, that an IAM role is authorized, or that encryption/KMS permissions work.

## 8. EFS in this architecture

EFS is **shared NFS file storage**, distinct from S3 object storage:

- EFS mount targets are placed inside VPC subnets across Availability Zones as needed.
- Security groups for mount targets allow NFS TCP **2049** from authorized EKS workloads.
- With EKS, the EFS CSI driver can provision or mount persistent volumes; pods see ordinary directories and files.
- Useful for shared working directories, libraries or files that genuinely require a shared filesystem.
- Not automatically necessary for an S3 batch pipeline. S3 is usually the better durable raw/processed data store; a pod can also use ephemeral disk.
- EFS is not a gateway endpoint or a way to route requests to S3.

## 9. S3 file arrival -> Lambda -> MWAA -> EKS

Use separate S3 buckets/prefixes for **pipeline code** and **incoming business data**:

- `s3://example-mwaa-dags/dags/` — DAG definitions consumed by MWAA.
- `s3://example-raw/customer/` — arriving input data.
- `s3://example-curated/customer/` — processed outputs.

A simple trigger path:

```mermaid
sequenceDiagram
    participant Src as Source
    participant S3 as S3 raw bucket
    participant EB as EventBridge
    participant L as Lambda
    participant A as MWAA Airflow
    participant K as EKS pod
    Src->>S3: PutObject(customer/file.csv)
    S3-->>EB: Object Created event
    EB-->>L: Matched event
    L->>A: Create DAG run (bucket,key)
    A->>K: Start and monitor processing pod
    K->>S3: GetObject via S3 VPC endpoint
    K->>S3: PutObject processed result
    K-->>A: Task completed/failed
```

Implementation notes:

1. Enable delivery of S3 events to EventBridge, or use direct S3 event notifications to supported targets. These are alternative integrations; don't accidentally install duplicate triggers.
2. Filter on bucket and relevant object-key prefix/suffix, with a clear plan to prevent output writes retriggering ingestion.
3. Lambda can use the MWAA-supported API to trigger a DAG run, subject to its IAM permissions and the Airflow/MWAA authorization model; specific integration API and network requirements vary by MWAA version.
4. DAG should receive the S3 bucket/key, not rely on constantly polling the whole bucket.
5. Airflow orchestrates; EKS does heavy processing. Implement retries, timeouts, monitoring, concurrency limits, idempotency, and deduplication.
6. If MWAA is privately networked and must reach EKS or supporting AWS services, configure appropriate security groups, routes, DNS and private endpoints/NAT as required.
7. If using SSE-KMS, verify KMS permissions and relevant KMS connectivity where needed.

## 10. Build it in increasing complexity

### Phase 1 — S3 and identity
- Create a disposable sandbox account or isolated lab.
- Create private S3 bucket with Block Public Access; upload sample CSV.
- Create a least-privilege IAM role; inspect `GetObject`/`ListBucket` differences.
- Verify the identity used by the application and test allowed and denied object paths.

### Phase 2 — VPC and S3 gateway endpoint
- Build VPC `10.0.0.0/16`, public and private subnet(s), and associate route tables.
- Use a small EC2 test instance inside the private subnet instead of EKS initially.
- Create **VPC > Endpoints > Create endpoint > AWS services > com.amazonaws.<region>.s3 > Gateway**; associate the private route table.
- Look for the AWS-managed S3 prefix-list route (`pl-...` -> `vpce-...`).
- Test with the AWS CLI. Confirm effective route and endpoint use, not merely success.

```bash
aws sts get-caller-identity
aws s3 ls s3://example-raw/
aws s3api head-object --bucket example-raw --key customer/2026-10-19/customer.csv
```

### Phase 3 — Endpoint restrictions
- Apply a narrow endpoint policy, and then carefully test an S3 bucket policy using `aws:SourceVpce` in the disposable lab.
- Verify allowed access through the endpoint and denied access outside it.
- Preserve a tested administrative recovery path and identify service integrations requiring exceptions.

### Phase 4 — EKS and workload identities
- Containerize the reader/writer; deploy in EKS private subnets.
- Give the pod an appropriately scoped IAM role (Pod Identity or IRSA).
- Test S3 over the gateway route; examine VPC CNI, DNS, security groups, and pod/node source IP translation.

### Phase 5 — Event-driven orchestration
- Create dedicated S3 raw and MWAA DAG buckets; enable S3 -> EventBridge events.
- Add an EventBridge filter and Lambda trigger.
- Deploy an MWAA DAG that runs the EKS workload and records success/failure.
- Validate duplicate events, retries, timeouts and run IDs. Add CloudWatch monitoring.

### Phase 6 — EFS, PrivateLink and hybrid
- Mount EFS on EKS only when an NFS shared-file requirement exists; validate TCP 2049 and CSI.
- Learn interface endpoints, private DNS, security groups and PrivateLink charges.
- Finally explore hybrid connectivity: OpenShift/on-premises -> VPN/DX -> interface endpoint -> S3, verifying routing, DNS and authentication independently.

### Cost awareness
An S3 gateway endpoint has no added gateway usage charge. EKS control planes, EC2, NAT gateways, MWAA, EFS, interface endpoints, storage and data transfer may incur ongoing charges. Set budgets and tear down the lab after testing.

## 11. Troubleshooting matrix

| Symptom | Candidate cause | First investigation |
| --- | --- | --- |
| `AccessDenied` / 403 | IAM, bucket policy, endpoint policy, KMS, SCP | Role identity and all applicable policies |
| Timeout to S3 interface endpoint | Route, firewall, SG, NACL | TCP/443 path from source to endpoint ENI |
| DNS resolution failure | DNS/resolver/conditional forwarding | Resolver rules and hostname resolution |
| Works through NAT but fails with gateway endpoint | Route table association or endpoint policy, bucket restriction | Private route table, endpoint policy and bucket policy |
| On-premises cannot reach S3 gateway endpoint | Gateway endpoints are not transitively accessible | S3 interface endpoint + VPN/DX/private DNS |
| EKS can read S3 but cannot pull container images | Other required AWS service endpoints/NAT absent | ECR API, ECR DKR and supporting S3 access |
| File triggers twice | S3/EventBridge retries or duplicate rules | Idempotency key, filter rules, deduplication |
| Airflow DAG runs but pod cannot read S3 | EKS pod identity, SG/route, KMS or bucket restriction | IAM + effective network path, separately |

## 12. Interview / diagnostic questions

1. Does the client access S3 using the **public S3 hostname through NAT**, an **S3 gateway endpoint**, or an **interface endpoint**?
2. Which **VPC, subnet, route table, and endpoint ID** are actually in use?
3. What are the **effective IAM role, endpoint policy, bucket policy, and KMS policy**?
4. Does a corporate **proxy** sit in the path? What is the source IP **as seen by the destination**?
5. If requests come from **on-premises**, is there VPN/Direct Connect and correctly configured **private DNS**?
6. Which security group allows TCP/443 to an **interface endpoint**, or TCP/2049 to **EFS**?
7. Does S3 events trigger Lambda **directly** or through **EventBridge**? Who starts the Airflow DAG?
8. What prevents duplicate files and events from creating duplicate data?

## 13. Further reading (official AWS docs)

- [Amazon VPC fundamentals](https://docs.aws.amazon.com/vpc/latest/userguide/what-is-amazon-vpc.html)
- [S3 gateway endpoints](https://docs.aws.amazon.com/vpc/latest/privatelink/vpc-endpoints-s3.html)
- [S3 interface endpoints and PrivateLink](https://docs.aws.amazon.com/AmazonS3/latest/userguide/privatelink-interface-endpoints.html)
- [S3 bucket policy with VPC endpoint restrictions](https://docs.aws.amazon.com/AmazonS3/latest/userguide/example-bucket-policies-vpc-endpoint.html)
- [Amazon MWAA user guide](https://docs.aws.amazon.com/mwaa/latest/userguide/what-is-mwaa.html)
- [EKS user guide](https://docs.aws.amazon.com/eks/latest/userguide/what-is-eks.html)
- [Amazon EFS user guide](https://docs.aws.amazon.com/efs/latest/ug/whatisefs.html)
- [EventBridge S3 events](https://docs.aws.amazon.com/AmazonS3/latest/userguide/ev-events.html)

## 14. S3 → SQS → Databricks file-arrival triggers (2026-10-26)

### Why this is a separate architecture

In the earlier **S3 → EventBridge → Lambda → MWAA → EKS** design, Lambda explicitly starts an Airflow DAG. For a Databricks Workflows job, there is a different supported design when **SNS is unavailable** and the team wants to use **SQS directly**. Do not confuse an SQS queue with a compute scheduler: SQS stores notifications; Databricks' file-arrival trigger decides when to start the job.

```mermaid
flowchart LR
    Producer["Source system"] -->|"PutObject"| S3[("S3 landing bucket")]
    S3 -->|"s3:ObjectCreated:* notification"| SQS[("SQS Standard queue")]
    SQS -->|"Provided file events"| UC["Unity Catalog external location"]
    UC -->|"File arrival signal"| Trigger["Databricks Workflows file arrival trigger"]
    Trigger --> Job["Databricks job: Python/PySpark standardization"]
    Job -->|"Read files"| S3
    Job -->|"Write results"| Out[("S3 output / Iceberg target")]
```

The S3-to-SQS event path and the job's later S3 data reads are **different connections**. An event message contains object metadata, not the CSV/Parquet file contents.

### AWS-side setup

1. Create an **SQS Standard queue** in a supported region. S3 event notifications cannot directly target SQS FIFO queues. Configure encryption and KMS permissions as appropriate.
2. Add an **SQS resource policy** allowing `s3.amazonaws.com` to call `sqs:SendMessage`, constrained to the exact source bucket ARN (`aws:SourceArn`) and account (`aws:SourceAccount`). If the queue uses a customer-managed KMS key, ensure the producer has the necessary KMS permissions.
3. Configure **S3 Event notifications** on the landing bucket for `s3:ObjectCreated:*`, pointing directly to the queue. Use a suitable prefix (e.g. `incoming/`) and suffix (e.g. `.csv`) filter to avoid unwanted triggers.
4. Ensure the IAM role used by the Databricks storage credential has the **documented SQS permissions** to inspect the queue and consume/delete messages, as well as the appropriate S3 access. Check the current Databricks requirements rather than blindly copying a permissive policy.
5. Verify the bucket, queue and Databricks workspace/Unity Catalog configuration meet regional and organizational requirements.

### Databricks-side setup

1. Configure a **Unity Catalog storage credential** and **external location** covering the S3 landing path.
2. For that external location, select **Provided file events** and configure the **SQS queue URL** according to the workspace's file-event settings. The queue is configured at the external-location/file-events layer, not as an arbitrary SQS setting on each job.
3. Create a **Databricks Workflows job** that runs the Python/PySpark standardization framework.
4. Enable the job's **File arrival** trigger for the supported S3 location/volume path, and test an upload.
5. Confirm the event reaches SQS, the Databricks trigger observes it, the job starts, and the framework processes the expected object(s). Validate the exact UI, permissions and supported features against the current workspace version.

**SNS and Lambda are not required for this direct S3 → SQS → Databricks design.** Also, lack of AWS PrivateLink does not inherently prevent this pattern: PrivateLink is a separate network-connectivity control. The configured AWS/Databricks network path, endpoint restrictions, IAM, SQS queue policy and KMS access must still work.

### Operational rules and failure cases

| Question / failure | What to check |
| --- | --- |
| S3 object exists but no SQS message | S3 notification enabled, event type, prefix/suffix filter, SQS queue policy, region, encryption |
| Message arrives but Databricks doesn't trigger | External location's Provided file events, queue URL, Databricks permissions, file-arrival trigger status, supported path |
| Job starts but can't read the object | S3 authorization, Unity Catalog privileges, bucket policy, VPC endpoint restrictions, KMS |
| Same object processed twice | S3 notifications are at-least-once; use an idempotency key or durable processed-file audit |
| Messages arrive out of order | Do not assume ordered delivery from S3 events or SQS Standard |
| Several files arrive together | A file-arrival trigger is not guaranteed to produce exactly one job run per object; discover and deduplicate inputs inside the job |
| A separate consumer drains the queue | SQS consumers can compete for and delete messages; avoid sharing one event queue between unrelated consumers |

### Comparing the two triggering patterns

| Design | Who launches the workload? | When it fits |
| --- | --- | --- |
| S3 → EventBridge → Lambda → MWAA → EKS | Lambda triggers Airflow; Airflow starts/monitors EKS | AWS-native Airflow orchestration and Kubernetes processing |
| S3 → SQS → Databricks Provided file events → File arrival trigger → Job | Databricks Workflows trigger starts the Databricks job | Databricks scheduling when SNS is unavailable and direct SQS is supported |
| S3 → SQS → custom polling application | The application polls SQS and decides what to run | A custom consumer, not equivalent to a managed Databricks file-arrival trigger |

The second design does **not** require an always-running Auto Loader stream merely to launch a Databricks Workflows file-arrival-triggered job. Auto Loader is a separate ingestion option that can also consume file notifications.

### Practical verification

1. Upload `incoming/test_001.csv`; verify that a Databricks job run begins and the file is processed.
2. Upload a file outside the notification filter; verify it does not create a matching event.
3. Upload multiple files quickly; verify all are eventually processed once in your **data output**, even if notifications are duplicated.
4. Retry a failed run and re-upload the same object; ensure the standardization framework's audit/idempotency logic prevents duplicate writes.
5. Check CloudWatch/SQS metrics, Databricks job history and permissions when a stage fails.

For the focused walkthrough also see [the separately created Databricks/SQS notes](../docs/AWS_LEARNING_NOTES.md).

**References:** [AWS S3 Event Notifications](https://docs.aws.amazon.com/AmazonS3/latest/userguide/EventNotifications.html), [Databricks file arrival triggers](https://docs.databricks.com/aws/en/jobs/file-arrival-triggers), [Databricks file events](https://docs.databricks.com/aws/en/ingestion/cloud-object-storage/file-events).


## 15. On-premises VM → corporate proxy → Databricks: firewall and allowlist troubleshooting (2026-10-28)

### The real scenario and the key question

A developer can connect from **VS Code** to a Databricks workspace using an HTTP/HTTPS proxy on **port 9090**, but running the same Python code from an **on-premises VM** results in a **timeout**. A corporate proxy name resembling \`WLN...\` was mentioned; the actual proxy hostname, VM routing and firewall configuration were **not confirmed**. The number \`9090\` by itself is only a **port**, not a reachable proxy address.

The critical distinction is **source VM → proxy** versus **proxy → Databricks**. Even if the corporate proxy's public egress IP is already allowlisted by Databricks, a different VM must still be able to **reach and use** that proxy.

\`\`\`mermaid
flowchart LR
    DEV["VS Code workstation"] -->|"HTTP proxy :9090 (working)"| P["Corporate forward proxy"]
    VM["On-premises VM"] -.->|"TCP :9090 timeout (reported)"| P
    P -->|"HTTPS CONNECT to :443"| FW["Corporate egress firewall / policy"]
    FW -->|"Public proxy egress IP"| DB["Databricks workspace HTTPS endpoint"]
    IP["Destination IP allowlist"] -.->|"Evaluates egress IP"| DB
\`\`\`

This is a **conceptual proxy architecture**, not proof that either workstation or VM actually uses the same proxy host or egress route. In particular, a \`localhost:9090\` setting in VS Code may be a **local tunnel or port-forward**, not a company-wide proxy listener. \`localhost\` on the VM means **the VM itself**, not the developer laptop.

### Proxy versus firewall versus destination IP allowlist

| Component | Main job | Example failure |
| --- | --- | --- |
| Forward proxy | Receives a client request, establishes an outbound connection to an allowed destination and relays traffic | Proxy requires authentication or refuses CONNECT |
| Firewall | Allows/blocks network flows based on IP, port, state and security policy | VM cannot open TCP to proxy on port 9090 |
| Destination IP allowlist | Allows inbound requests from approved public source IPs | Databricks rejects requests arriving from an unapproved egress IP |
| DNS | Resolves the actual proxy hostname and the Databricks hostname where appropriate | VM cannot resolve proxy FQDN |
| TLS / certificate trust | Validates the HTTPS server and possibly corporate TLS inspection | Certificate verification fails |
| Databricks token / identity | Authorizes API requests **after** network connectivity works | HTTP 401 or 403 from workspace API |

**Does the VM's IP need to be allowlisted in Databricks?** Usually **no**, *if* the VM really sends the request through the same approved corporate proxy egress path and the destination sees the approved public proxy IP. The VM's own address may still need to be permitted by the **proxy's client ACL**, internal firewall, and corporate network policies. If the VM bypasses the proxy, uses a different proxy egress IP, or connects through a private endpoint, the answer changes.

**Timeout versus HTTP 403:** a TCP timeout usually suggests a network reachability, filtering or proxy listener problem, whereas an HTTP 403 indicates some HTTP-speaking component responded. However, a proxy may itself generate HTTP 403 (forbidden CONNECT) and a timeout can occur at several stages. Use verbose diagnostics to identify **which hop** failed rather than assuming Databricks is the source.

### A repeatable diagnostic sequence (run from the failing VM)

Use the **actual proxy hostname** supplied by the network team, not just \`9090\`. Substitute the workspace's actual hostname and do not paste bearer tokens into shared logs.

\`\`\`bash
# 1. Check whether the VM has the expected proxy configuration.
env | grep -iE '^(http_proxy|https_proxy|no_proxy)='

# 2. Confirm the proxy hostname resolves.
getent hosts proxy.example.corp

# 3. Check basic TCP reachability to the proxy listener.
nc -vz -w 5 proxy.example.corp 9090

# 4. Force an HTTPS request through that proxy.
#    A successful CONNECT/TLS handshake, even followed by an
#    application HTTP 401, is different from a TCP timeout.
curl -v --connect-timeout 10 --max-time 25 \
  --proxy http://proxy.example.corp:9090 \
  https://example.cloud.databricks.com/

# 5. Use explicit environment variables if the Python library
#    honors standard proxy settings.
export HTTP_PROXY=http://proxy.example.corp:9090
export HTTPS_PROXY=http://proxy.example.corp:9090
\`\`\`

An \`HTTPS_PROXY\` value starting with \`http://\` is normal when the proxy itself speaks HTTP and uses the **CONNECT** method to tunnel TLS to an HTTPS destination. Confirm the specific SDK/library actually honors these variables; some clients require explicit proxy settings. \`NO_PROXY\` can accidentally bypass the proxy for matching hosts.

### Interpret the output before changing any policy

| Observation from failing VM | Likely next investigation |
| --- | --- |
| Proxy hostname cannot resolve | Corporate DNS, DNS search suffix, VPN, resolver configuration |
| TCP connection to proxy:9090 times out | VM outbound firewall, network ACL, routing, proxy inbound ACL or listener |
| TCP connection is refused | Wrong hostname/port or no service listening |
| Proxy returns \`407 Proxy Authentication Required\` | Proxy credentials / corporate identity configuration |
| Proxy returns \`403\` for CONNECT | Proxy destination allowlist, user/source policy or URL category restriction |
| CONNECT succeeds, then TLS certificate error | CA trust, corporate TLS interception or wrong hostname |
| TLS works, workspace API returns \`401\` | Databricks bearer token / OAuth authentication |
| TLS works, workspace API returns \`403\` | Workspace authorization, workspace IP access list or other policy; inspect response origin |
| Works from VS Code only | Compare proxy **hostname**, local tunnel, DNS, \`NO_PROXY\`, auth, VPN and egress route across environments |

A practical escalation request to the network team should include: **source VM private IP/subnet, actual proxy FQDN and port 9090, target Databricks hostname on TCP 443, test timestamp, whether TCP/CONNECT succeeds, and the precise error**. Do not send secrets, access tokens or internal certificate private keys.

### How this relates back to AWS VPCs and S3 endpoints

- A corporate proxy is **not** an S3 gateway VPC endpoint and is **not** AWS PrivateLink.
- A proxy may use a public egress path; an S3 gateway endpoint uses a **route-table S3 prefix-list** path; an S3 interface endpoint uses **private endpoint ENI IPs**.
- The **source IP visible to the destination** depends on which path is actually used. For a public service through a proxy, destination allowlisting commonly evaluates the proxy's public egress IP. For S3 via a VPC endpoint, use relevant endpoint-aware policy conditions such as \`aws:SourceVpce\`.
- A successful \`curl\` through a proxy proves only the tested network/TLS/API stage. It does not prove an EKS pod has IAM permissions to read S3, or that a Spark runtime can use a Unity Catalog Iceberg REST catalog.

**Takeaway:** first identify the precise source → proxy → destination path. Only then ask for a firewall rule, proxy ACL, public IP allowlist, IAM change, or VPC endpoint. These controls solve different problems.


## 16. S3 encryption, KMS, IAM keys, endpoints and security groups (2026-11-05)

This section connects the additional concepts raised in the AWS fundamentals lesson: **S3, KMS, endpoints/PrivateLink, IP allowlisting, security groups, and keys**. Keep the concepts separate: **IAM authorizes API calls; network controls provide/restrict connectivity; KMS controls cryptographic key usage; S3 stores objects.**

### Architecture: encrypted S3 reads from an EKS workload

\`\`\`mermaid
flowchart LR
    POD["EKS pod (private subnet)"]
    ID["EKS Pod Identity / IRSA role"]
    RT["VPC route table"]
    EP["S3 gateway endpoint"]
    S3[("S3 bucket / SSE-KMS object")]
    KMS["AWS KMS key"]
    POD -. "Temporary role credentials" .-> ID
    POD -->|"HTTPS GetObject"| RT
    RT --> EP --> S3
    S3 -. "S3 uses KMS for envelope encryption/decryption" .-> KMS
    ID -. "IAM permission" .-> S3
    ID -. "KMS authorization when required" .-> KMS
\`\`\`

**Important:** with S3 server-side encryption using KMS (SSE-KMS), the client typically sends a normal S3 request. S3 calls KMS on the object's behalf; the pod does **not** normally make a separate KMS API call to download the object. For an encrypted object, permissions to read the object and use the KMS key must both be valid. The S3 gateway endpoint carries the S3 request, not arbitrary direct KMS API traffic. A direct application KMS call from a fully private subnet may need NAT or a separate KMS **interface** endpoint.

### Four different things people call "keys"

| Term | Purpose | Safe usage |
| --- | --- | --- |
| S3 object key | Object name/path such as \`raw/customer.csv\` | Not a secret |
| IAM access key ID + secret access key | Long-lived programmatic AWS credentials | Avoid in EKS; prefer IAM roles with temporary credentials |
| KMS key | Cryptographic key managed by AWS KMS, used to protect data keys | Grant least-privilege key permissions; rotate according to policy |
| TLS encryption key/certificate | Secures HTTPS traffic in transit | Use TLS and validate certificates; separate from S3 at-rest encryption |

### S3 encryption choices

- **SSE-S3:** S3-managed server-side encryption, with no customer KMS key policy to maintain.
- **SSE-KMS:** S3 uses a KMS key. Offers centralized key policies, auditing and control, but can require KMS permissions and generate KMS request charges.
- **Client-side encryption:** the application encrypts data before uploading; the application also manages the corresponding decryption workflow.

S3 automatically encrypts new object uploads at rest by default using SSE-S3 unless another encryption option is selected. For SSE-KMS, check both the **IAM policy** and the **KMS key policy**; cross-account access can require explicit authorization on both sides. A missing \`kms:Decrypt\` authorization can produce S3 \`AccessDenied\` even when \`s3:GetObject\` is allowed.

### How the controls fit together

| Control | Question answered | Example |
| --- | --- | --- |
| IAM role | *Who may call S3/KMS?* | Pod role permits \`s3:GetObject\` and applicable \`kms:Decrypt\` |
| S3 bucket policy | *Which resource requests are allowed or denied?* | Require \`aws:SourceVpce\` for approved application paths, with tested exceptions |
| S3 gateway endpoint + route table | *How does a private VPC workload reach S3?* | S3 prefix-list route to \`vpce-...\` |
| Security group | *Which TCP flows may leave/enter an ENI?* | HTTPS egress to S3 prefix list; inbound 443 to an interface endpoint ENI |
| Public IP allowlist | *Which public egress IPs may access an exposed endpoint?* | Corporate proxy's public NAT IP for a public service |
| KMS key policy/grants | *May the encryption key be used?* | Authorize the relevant principal for decrypt/encrypt operations |

**Gateway versus interface endpoint:** an S3 **gateway endpoint** has no endpoint ENI or security group; routing and endpoint policy govern it. An S3 **interface endpoint** uses PrivateLink and has private ENI addresses with attached security groups. Do not confuse a security group with an IP allowlist in an S3 bucket policy.

### Beginner-friendly verification path

1. Create a sandbox S3 bucket with Block Public Access on; upload a small test file.
2. Assign an EC2 instance or EKS workload an IAM role with only the required S3 permissions; avoid static access keys.
3. Put the workload in a private subnet, associate an S3 gateway endpoint with its route table, and verify the S3 prefix-list route.
4. Read the object over HTTPS. Confirm network path and IAM independently.
5. Change the bucket's default encryption to SSE-KMS with an appropriate test key and upload a **new** test object. Check that reads succeed with correct KMS authorization and fail predictably when authorization is absent.
6. Only after successful access, experiment with a restrictive \`aws:SourceVpce\` bucket policy in the sandbox; include recovery access and do not accidentally lock out console or AWS service integrations.
7. Compare direct S3 calls with a corporate proxy route and document which source IP or endpoint context the destination actually sees.

**Common failure split:** timeout usually suggests routing, DNS, firewall or proxy reachability; HTTP 403 suggests authorization or a policy denial; KMS-specific errors suggest key permissions, key state or encryption configuration. Always inspect the precise error and request path rather than guessing.

Official references: [S3 default encryption](https://docs.aws.amazon.com/AmazonS3/latest/userguide/bucket-encryption.html), [SSE-KMS](https://docs.aws.amazon.com/AmazonS3/latest/userguide/UsingKMSEncryption.html), [S3 gateway endpoints](https://docs.aws.amazon.com/vpc/latest/privatelink/vpc-endpoints-s3.html), [S3 interface endpoints](https://docs.aws.amazon.com/AmazonS3/latest/userguide/privatelink-interface-endpoints.html), [EKS Pod Identity](https://docs.aws.amazon.com/eks/latest/userguide/pod-identities.html).


## 17. AWS IAM delegation, Databricks Unity Catalog external locations, and managed file events (2026-11-05 to 2026-11-06)

### Scenario from the learning discussion

A Databricks Unity Catalog external location named `test` points to `s3://new-test-dbx-wksp/test`. A storage credential backed by an AWS IAM role is used to access the bucket. During troubleshooting, a role tag referring to a different bucket/location was noticed, and an attempt to change the external location's storage credential failed because the location had a **dependent managed file event queue**.

**Important diagnostic distinction:** an IAM role's descriptive tag is not, by itself, the S3 access control. Inspect the role's actual IAM permission policies, trust policy, any permissions boundary, relevant S3 bucket policy, KMS key policy, and Databricks storage credential configuration. A mismatched tag may indicate a provisioning mistake, but it does not independently prove why S3 returned `AccessDenied`.

### Who trusts whom?

```mermaid
flowchart LR
    UC["Databricks Unity Catalog\nStorage Credential"]
    STS["AWS STS\nAssumeRole"]
    ROLE["AWS IAM Role\nTrust + permission policies"]
    S3[("S3 bucket\nnew-test-dbx-wksp/test")]
    EVENTS["Managed file events\nqueue / notification resources"]
    UC -->|"Authorized role assumption"| STS
    STS --> ROLE
    ROLE -->|"S3 object and bucket actions"| S3
    ROLE -.->|"Event setup and consumption permissions as required"| EVENTS
    S3 -.->|"Object creation notifications"| EVENTS
```

- **Trust policy:** determines which authorized principal can assume the role, usually with conditions required by the Databricks storage credential integration. An external ID, when used, protects cross-account role assumption against confused-deputy attacks.
- **Permissions policy:** defines which S3 object and bucket actions the assumed role can perform. Object access and bucket-level operations may need separate ARN resource scopes.
- **Bucket policy:** can further permit or explicitly deny requests, including requests restricted to particular principals, network paths, or conditions.
- **KMS policy:** matters when objects use SSE-KMS. Having `s3:GetObject` does not necessarily grant `kms:Decrypt`.
- **Unity Catalog grants:** govern which Databricks principals can use storage credentials, external locations, and tables. They do not replace AWS IAM permissions.

### Why changing the storage credential failed

The reported Databricks error said the external location had a **dependent managed file event queue**, and instructed the operator to ensure the new credential could manage that queue and use a force option, or disable file events, update the credential, then re-enable file events to establish a new queue.

This is not just a simple S3 object-read issue. File-event support may involve S3 notification configuration, SQS queue permissions, and lifecycle operations on cloud resources. Replacing the credential without handling those dependencies can break event-driven ingestion.

**Safe change procedure (non-production first):**

1. Record the existing external location URL, current credential, role ARN, IAM and trust policies, KMS settings, file-event status, queue configuration, and Databricks grants. Preserve the original role and permissions for rollback.
2. Validate the proposed new IAM role's trust relationship and least-privilege S3 access against the exact target bucket and prefix. Check required file-event management permissions separately; do not assume object read/write is sufficient.
3. Check the external location's dependent file-event resources. Choose between a supported credential migration that preserves the existing queue and a controlled disable/re-enable sequence that creates or reconfigures event resources.
4. Apply the credential change only with approved permissions and a rollback plan. Do not use a force option merely to suppress the dependency warning.
5. Validate both **data access** and **file-event delivery** after the change. Upload a unique test object, confirm the expected event/queue behavior, and verify the downstream ingestion trigger.
6. Confirm no other tables, jobs, or locations rely on the original credential before retiring anything. Retain audit evidence of the change.

### External location vs Iceberg table vs file event trigger

These are three distinct layers:

| Layer | Purpose | What it does not guarantee |
| --- | --- | --- |
| UC external location | Governs an approved S3 path and the storage credential used for access | Does not automatically create a table or make a directory an Iceberg table |
| Iceberg table | Adds a table schema, metadata, snapshots, and supported read/write semantics | Does not itself configure S3 object-created notifications |
| Managed file events / SQS | Detects new object arrivals and supports event-driven ingestion | Does not grant table privileges or replace S3/KMS authorization |

Whether an Iceberg table can be created at the external location depends on the selected Databricks table type, supported catalog features, required UC privileges, and the location's storage configuration. Do not infer table support from a successful external-location connection test alone.

### Troubleshooting matrix

| Symptom | Investigate first |
| --- | --- |
| S3 `AccessDenied` | Effective IAM role permissions, bucket policy, KMS, trust/role assumption, requested key/prefix |
| Role tag differs from target bucket | Provisioning intent versus actual trust/permission policies; tag alone is not proof |
| Credential update blocked by managed queue | File-event dependencies and queue-management permissions; controlled migration strategy |
| Files readable but trigger does not fire | Event notification filters, queue policy, file-event enablement, permissions and delivery |
| Trigger fires but Iceberg ingestion fails | Table type, UC privileges, table metadata and job logic |

**Security rule:** do not widen an existing production IAM role to solve a test-bucket issue without approval. Prefer a separately scoped role/credential when isolation is required, and preserve the original role until migration is verified.

References: [Databricks AWS storage credentials](https://docs.databricks.com/aws/en/connect/unity-catalog/cloud-storage/storage-credentials), [Databricks external locations](https://docs.databricks.com/aws/en/connect/unity-catalog/cloud-storage/external-locations), [AWS IAM roles and trust policies](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles.html), [S3 event notifications](https://docs.aws.amazon.com/AmazonS3/latest/userguide/EventNotifications.html).


## Hybrid connectivity case study: five on-prem edge nodes → S3 via PrivateLink

On 2026-11-15, reviewed the corporate **source-IP template**, **destination endpoint-IP template**, firewall request on **TCP 443**, private Direct Connect/VPN path, S3 **interface** VPC endpoint ENIs, endpoint **security group**, and independent S3 IAM/bucket/endpoint authorization. All IP examples are illustrative.

- [Open full architecture diagram](./OnPrem_Edge_to_S3_PrivateLink.svg)
- [Read the editable Mermaid diagram and detailed walkthrough](./OnPrem_Edge_to_S3_PrivateLink.md)

**Distinguish** corporate firewall logical templates (IP group objects) from AWS security groups (ENI-level network controls). On-prem cannot access S3 through a VPC-only **gateway** endpoint. Verify the effective source IP after NAT, DNS configuration, ENI private IP changes, and routing.


## Spark on Amazon EKS: secure column encryption and Snowflake round-trip (2026-11-18 to 2026-11-19)

### Workload and trust boundaries

A proposed benchmark processes approximately **700 million rows with eight columns**, encrypts **seven mixed-type columns** in Spark on Amazon EKS, writes ciphertext to Snowflake, then reads and decrypts it in Spark on EKS. Snowflake is a **storage/processing destination**, not the holder of the application decryption key and not the authentication mechanism for the encryption keys. The design remains a proposal until the round-trip tests pass.

```mermaid
flowchart LR
    SOURCE["Source data / Spark input"]
    POD["Spark driver + executors on EKS"]
    ID["EKS Pod Identity or IRSA\nIAM role"]
    KMS["AWS KMS / approved key service"]
    SF[("Snowflake table\nCiphertext + encryption metadata")]
    CHECK["Spark decrypt + row-level verification"]
    SOURCE --> POD
    POD -->|"Encrypt seven columns"| SF
    SF -->|"Read encrypted columns"| CHECK
    ID -->|"Authorized key-service calls"| KMS
    POD -.->|"Obtain or unwrap protected data key"| KMS
    CHECK -.->|"Authorized key operations"| KMS
```

**Separate the layers:** IAM/Pod Identity authenticates the EKS workload to AWS services; KMS protects keys and enforces key-use permissions; application-layer AES-GCM encrypts the actual field values; RSA public/private keys, when required, wrap and unwrap small symmetric keys. S3 SSE-KMS and Snowflake's own at-rest encryption protect storage independently and do **not** replace application-layer encryption.

### Recommended envelope-encryption design

1. Agree on a versioned ciphertext contract across source and consumer: algorithm, key ID/version, wrapped data key, nonce/IV, authentication tag, encoding, and original data type/null representation.
2. Generate a fresh AES-256 data key at an approved granularity (for example, per batch); encrypt values with AES-256-GCM using a **unique nonce per encryption under that key**. Do not reuse a nonce after Spark retries or speculative execution. Define how row/column identity is bound via authenticated associated data.
3. If the source must encrypt with a public key, use RSA-OAEP with SHA-256 to **wrap the AES key**, not to encrypt every full row or column directly. Protect the private key in an approved key-management system. AWS KMS asymmetric RSA decrypt operations can unwrap compatible RSA-OAEP ciphertext, subject to key specifications, API limits, permissions, and cross-system interoperability tests. KMS cannot directly decrypt an AES-GCM payload.
4. Store only ciphertext and required **nonsecret** decryption metadata in Snowflake. Never log plaintext values, private keys, or raw unwrapped AES keys. Plan for key rotation, error handling, audit trails, and least-privilege access.
5. First prove a 10,000-row encrypt → Snowflake write → read → decrypt round trip with exact type/null fidelity and zero mismatches; then benchmark 1M, 10M, 100M, and finally 700M rows. Verify authenticated decryption rejects tampering.

### EKS sizing and networking checklist

An **initial benchmark configuration, not a production recommendation**, is a Spark driver with 4 vCPU / 16 GiB, **16 executors × 4 vCPU / 16 GiB**, and roughly **256 partitions**. Adjust after observing row widths, ciphertext expansion, serialization, CPU, memory, network throughput, Snowflake connector behavior, and shuffle/retry costs. Benchmark encryption CPU, Snowflake I/O, and decryption independently before scaling.

- Use **EKS Pod Identity or IRSA** to bind the Spark service account to a narrowly scoped IAM role for any AWS KMS or S3 calls. Avoid static AWS keys in pod environment variables.
- Verify VPC DNS, subnet routes, security groups, network policies, corporate proxy rules where applicable, and outbound TLS access to Snowflake and KMS. If using a **KMS interface VPC endpoint**, configure private DNS, endpoint security groups, and endpoint/IAM/key policies; a private endpoint alone does not authorize cryptographic operations.
- Use S3 gateway/interface endpoints only for actual S3 traffic (for example staging or checkpoints); an S3 endpoint does **not** provide connectivity to Snowflake or KMS.
- Test executor retries, speculative execution, key-service throttling, task concurrency, secret exposure in Spark logs, and Snowflake connector compatibility before extrapolating to hundreds of millions of rows.

**Design warning:** a label such as “AES 2048 strength” conflates algorithm and key sizes. AES-256 uses a 256-bit symmetric key; RSA-2048 is an asymmetric key size. Confirm the actual key format, allowed RSA padding/hash, and ciphertext contract before coding.

References: [AWS KMS asymmetric encryption](https://docs.aws.amazon.com/kms/latest/developerguide/symmetric-asymmetric.html), [AWS KMS Decrypt API](https://docs.aws.amazon.com/kms/latest/APIReference/API_Decrypt.html), [EKS Pod Identity](https://docs.aws.amazon.com/eks/latest/userguide/pod-identities.html), [VPC interface endpoints for KMS](https://docs.aws.amazon.com/kms/latest/developerguide/kms-vpc-endpoint.html).

## AWS CLI through a corporate forward proxy on Windows (2026-11-24)

This extends sections 7 and 15 with a Windows PowerShell example for an AWS CLI login timeout. Use a generic proxy hostname in shared documentation; obtain the real hostname and port from your network team.

```mermaid
flowchart LR
    A["Windows PowerShell / AWS CLI"] -->|"TCP 8888 (example)"| B["Corporate forward proxy"]
    B -->|"HTTPS CONNECT / TCP 443"| C["AWS authentication and API endpoints"]
    A -->|"Browser-based sign-in if required"| D["Browser / identity provider"]
```

Set process-scoped environment variables in the same PowerShell session that launches the CLI. The proxy URL can use HTTP even for HTTPS destinations because the proxy can tunnel TLS using CONNECT.

```powershell
$env:HTTP_PROXY = "http://proxy.example.com:8888"
$env:HTTPS_PROXY = "http://proxy.example.com:8888"
$env:NO_PROXY = "localhost,127.0.0.1"

Get-ChildItem Env:*PROXY*
Test-NetConnection -ComputerName proxy.example.com -Port 8888
curl.exe -v --connect-timeout 10 --proxy $env:HTTPS_PROXY https://sts.us-east-2.amazonaws.com/
aws --version
aws login --region us-east-2
```

Preserve any organization-required NO_PROXY entries rather than blindly replacing them. The example is for a workstation, not an EC2 instance or EKS pod. On EC2, proxy exclusions may also be required for the instance metadata service. Do not include proxy credentials in shared logs. Use an approved corporate CA bundle if TLS inspection requires one; do not disable certificate verification.

The STS request is an unsigned connectivity probe, not an authentication test. An HTTP response from AWS can demonstrate reachability even if the request is rejected. It does not prove that every endpoint required by the login flow is reachable. Browser proxy settings may differ from the CLI's environment. The login command requires a CLI version supporting it; IAM Identity Center profiles may instead use `aws sso login --profile <profile>` as appropriate.

| Observation | Next diagnostic step |
|---|---|
| TCP test fails | Check DNS, VPN, route, source firewall and proxy listener/ACL. |
| Proxy returns 407 or rejects CONNECT | Check approved proxy authentication and destination allowlist. |
| TLS certificate verification fails | Check the approved corporate CA chain and CLI CA bundle configuration. |
| STS responds but login times out | Identify the actual failing authentication endpoint and check browser and CLI proxy paths separately. |
| Login succeeds but an AWS API returns AccessDenied | Inspect the active identity and applicable IAM/resource policies; do not assume a firewall failure. |

After login, run `aws sts get-caller-identity --region us-east-2` (with the appropriate profile if applicable) to verify the active identity. A successful identity check does not establish S3 or KMS permissions. A login timeout alone is not proof of an IAM denial or a missing firewall rule. Keep public proxy egress distinct from the private S3 endpoint path used by workloads.

Reference: [AWS CLI proxy configuration](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-proxy.html).
