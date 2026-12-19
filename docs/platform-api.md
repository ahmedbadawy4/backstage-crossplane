# The platform API

Product teams ask for infrastructure by creating one of two Kubernetes resources. They do it through a Backstage template, which opens a pull request, or by hand. Crossplane turns each request into AWS resources. The platform team owns the API and the rules. A request that breaks a rule is rejected when it is applied, and by CI before that.

The resources are namespaced. A team puts its requests in the namespace named after the team.

## ObjectStore

An S3 bucket that is always encrypted (SSE-S3) and always blocks public access. Defined in [`crossplane/apis/objectstore`](../crossplane/apis/objectstore).

| Field | Meaning |
|---|---|
| `owner` | The team. Becomes the `owner` cost allocation tag. Required. |
| `environment` | `dev`, `staging` or `prod`. Becomes a tag. Required. |
| `region` | `eu-north-1` (default), `eu-west-1` or `eu-central-1`. |
| `versioning` | Keep old versions of objects. Default `true`. |
| `forceDestroy` | Allow deleting a bucket that still has objects. Default `false`. |
| `bucketName` | Status. The name of the bucket in AWS. |
| `arn` | Status. The ARN of the bucket. |

Rules: in `prod`, `forceDestroy` must not be `true` and `versioning` must not be `false`.

Composed AWS resources: `Bucket`, `BucketVersioning`, `BucketServerSideEncryptionConfiguration`, `BucketPublicAccessBlock`. The composition uses the patch-and-transform function.

## PostgresInstance

A PostgreSQL instance on Amazon RDS. Storage is always encrypted, the instance is never public, and the master password is generated and kept in a Secret. Defined in [`crossplane/apis/postgres`](../crossplane/apis/postgres).

| Field | Meaning |
|---|---|
| `owner` | The team. Becomes a tag. Required. |
| `environment` | `dev`, `staging` or `prod`. Required. |
| `region` | `eu-north-1` (default), `eu-west-1` or `eu-central-1`. |
| `size` | `small` (default), `medium` or `large`. Maps to `db.t4g.micro`, `db.t4g.medium` and `db.m7g.large`. |
| `storageGB` | 20 to 1000. Default 20. |
| `version` | PostgreSQL major version: `15`, `16` (default) or `17`. |
| `subnetIds` | At least two private subnets. Required. |
| `securityGroupIds` | At least one security group. Required. |
| `endpoint` | Status. The address that applications connect to. |
| `port` | Status. The port. |

What `environment` changes:

| | `dev` and `staging` | `prod` |
|---|---|---|
| Multi-AZ | no | yes |
| Backup retention | 1 day | 14 days |
| Deletion protection | no | yes |
| Final snapshot on delete | skipped | taken |

Rules: in `prod`, `size` must be `medium` or `large` and `storageGB` must be at least 50.

Composed AWS resources: `SubnetGroup` and `Instance`. The composition uses the go-templating function, because the size mapping and the per-environment settings are easier to read as code than as patches.

## How a rule is enforced

1. The XRD holds the rules as OpenAPI schema (types, enums, bounds, patterns) and as CEL expressions for rules that compare fields.
2. The Backstage form offers only values that the API accepts. `scripts/platformcheck.py` fails CI when a form and the API drift apart.
3. `crossplane resource validate` runs the same schema and CEL rules offline in CI, on the examples and on examples that must be rejected.
4. The API server applies them again when the resource is created.
