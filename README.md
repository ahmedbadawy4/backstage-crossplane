# backstage-crossplane

A self-service platform in files: Backstage templates let a product team ask for an S3 bucket or a PostgreSQL database, and Crossplane compositions turn the request into AWS resources. The platform team writes the rules once, in the API, and the rules are checked in CI.

> **Status.** A reference setup and an experimental example, not deployed anywhere. Nothing here is applied to a cluster and nothing reaches AWS. CI renders the compositions with Crossplane's own tooling, validates the result against the provider schemas, and checks that the Backstage templates and the API agree. The Backstage app itself, a GitOps controller, a cluster and an AWS account are not part of this repository, and `backstage/app-config.yaml` was not run in CI.

## How a request flows

```mermaid
flowchart LR
  dev[Developer] --> tpl[Backstage template]
  tpl --> pr[Pull request to the GitOps repository]
  pr --> merged[Merged request: ObjectStore or PostgresInstance]
  merged --> gitops[GitOps controller applies it]
  gitops --> xr[Crossplane resource in the team namespace]
  xr --> comp[Composition pipeline]
  comp --> aws[S3 and RDS resources in AWS]
  xr -.-> plugin[Backstage Kubernetes plugin shows its status]
```

The developer fills in a form. The template renders a small manifest and opens a pull request, so every request is reviewed and has a history. After the merge, a GitOps controller (Argo CD or Flux, not included) applies the manifest. Crossplane reads it and creates the AWS resources. The manifest also carries a catalog entry, so the database or bucket shows up in Backstage with its owner.

## What is in the repository

| Path | What it holds |
|---|---|
| [`crossplane/apis/objectstore`](crossplane/apis/objectstore) | The `ObjectStore` API and its composition (patch-and-transform function): a bucket with encryption, a public access block and optional versioning. |
| [`crossplane/apis/postgres`](crossplane/apis/postgres) | The `PostgresInstance` API and its composition (go-templating function): an RDS instance with sizes, and different settings for production. |
| [`crossplane/install`](crossplane/install) | Pinned providers and functions, the AWS identity the platform uses, and read-only access for Backstage. |
| [`crossplane/examples`](crossplane/examples) | Requests that must be accepted, and `invalid/` requests that must be rejected. |
| [`crossplane/tests`](crossplane/tests) | What each valid example must render to. |
| [`backstage/templates`](backstage/templates) | The two Backstage templates and the manifests they render. |
| [`backstage/catalog`](backstage/catalog) | Example teams, the platform system and the location file that lists them. |
| [`backstage/app-config.yaml`](backstage/app-config.yaml) | The platform part of a Backstage configuration. |
| [`scripts/platformcheck.py`](scripts/platformcheck.py) | The cross-checks between the API, the templates and the docs. |
| [`docs/platform-api.md`](docs/platform-api.md) | The two APIs and the rules, for the people who use them. |

## The rules of the platform

The API carries the rules, so they hold no matter how a request arrives.

- Buckets are always encrypted and always block public access.
- Databases are always encrypted and never public. The password is generated and kept in a Secret.
- In `prod`, a bucket keeps versioning on and cannot be force-destroyed. A database must be `medium` or `large`, with at least 50 GB, Multi-AZ, 14 days of backups and deletion protection.
- Teams choose from enums and ranges. They cannot ask for a bucket that is public, or a database size that the platform does not offer.

## What CI checks

| Job | What it does |
|---|---|
| Python and YAML lint, unit tests | `ruff`, `mypy`, `yamllint` and `pytest`. |
| Templates, APIs and docs agree | `scripts/platformcheck.py check`: every example fits its API schema with no unknown fields, every form offers only values the API accepts, every template renders to a valid request, every composition points at its API and known functions, every field is in the docs. It also validates the catalog entries and the templates against Backstage's own JSON schemas. |
| Crossplane render and validate | With the Crossplane CLI (version and checksum pinned): validates the XRDs and compositions, renders every example through the real functions in containers, validates the rendered AWS resources against the provider schemas, and compares them with `crossplane/tests`. Every file in `examples/invalid` must be rejected, for the reason it names. |

## Design choices

- **Crossplane 2 style.** Namespaced composite resources, so a team's requests live in the team's namespace. No claims. Compositions use pipeline mode.
- **Two functions on purpose.** The bucket composition is a list of patches. The database composition needs a size map and per-environment settings, which read better as a template.
- **Rules in the API, not only in the form.** A form can be bypassed. The XRD cannot.
- **A request is a pull request.** Review and history come from Git, not from a custom approval system.
- **Cross-checks instead of trust.** A form and an API written by hand drift apart. CI fails when they do.

## Limits

- Not deployed, so how the compositions behave on a real cluster and in a real AWS account is not shown here. Status fields are filled only when Crossplane observes the AWS resources, which a render does not do.
- The subnet and security group IDs in the examples are placeholders. In a real platform the network would come from the platform, not from the team.
- The template skeletons use a small subset of the template language (`${{ values.x }}` and `${{ values.x | dump }}`), which the cross-check can render. Backstage was not run against the templates.
- `example-org`, `platform.example.org` and the teams are placeholders.
- No Backstage app is included, so no plugin versions are pinned here.

## Checks you can run

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt

ruff check . && ruff format --check .
mypy
yamllint -c .yamllint.yaml .
pytest
python scripts/platformcheck.py check
```

The render and validate steps need the Crossplane CLI and Docker. They are in [`.github/workflows/ci.yaml`](.github/workflows/ci.yaml).

## License

Copyright 2026 Ahmed Badawy. Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0-only). You may use, change and share it under those terms, and if you run a changed version as a network service you must offer its source to the users of that service. See [LICENSE](LICENSE).
