# Search

DocFlow searches file names, tags, categories and the text inside documents. Results are
ranked, with a highlighted snippet of the matching text, and each user only ever sees
their own files.

Text is extracted from:

| Type | Notes |
|------|-------|
| PDF | Text-based PDFs. Scanned PDFs (images of text) have no text to extract. |
| Word (`.docx`, `.doc`) | `.docx`: paragraphs and tables. Old binary `.doc` (Word 97-2003) via `catdoc`, installed in the API image. |
| Excel (`.xlsx`) | Sheet names and text cells. Numbers and formulas aren't indexed. |
| PowerPoint (`.pptx`) | Slide text in order, then speaker notes. |
| OpenDocument (`.odt`, `.ods`, `.odp`) | Text, spreadsheet cells and slides. |
| Plain text, CSV, Markdown, XML, JSON | JSON is indexed by its keys and values. |

Other types (images, audio, video, archives, old `.xls`/`.ppt`) are found by name, tags
and categories. Files over 50 MB aren't parsed, Office files that unpack to more than
100 MB of XML are skipped, and only the first 500,000 characters of a document's text are
indexed.

Search runs on **OpenSearch** or **Elasticsearch**. It's optional: with `SEARCH_URL` unset,
or the cluster down, DocFlow works as before and `GET /v2/search` answers `503`. The UI
then falls back to matching file names in the browser.

## How it works

- After an upload, the API extracts the text in a background task and indexes it, so
  uploads aren't slowed down.
- Renames, tag changes, trash, restore, archive and permanent deletes update the index the
  same way. A document in the trash stays in the index marked as deleted (search skips it),
  so restoring it doesn't need the text extracted again.
- The database stays the source of truth: every search hit is checked against it before
  it's returned, so a lagging index can't show a deleted file or someone else's.
- If an index update fails (for example while the cluster is restarting), the API logs a
  warning and carries on. Run the reindex command below to catch up.

## Local development

`docker compose up` starts OpenSearch 3.3 (single node, security off, port 9200 on
localhost only) and points the API at it. Nothing to configure.

After the first start, index the files you already have:

```shell
docker compose exec api python -m app.scripts.reindex
```

## Deploying

Set these in `app/.env`:

| Variable | Meaning |
|----------|---------|
| `SEARCH_URL` | Cluster URL, e.g. `https://my-deployment.es.us-east-1.aws.elastic.cloud`. Empty turns search off. |
| `SEARCH_INDEX` | Index name. Default `docflow-documents`. |
| `SEARCH_USERNAME`, `SEARCH_PASSWORD` | Basic auth (self-hosted OpenSearch or Elasticsearch). |
| `SEARCH_API_KEY` | Elasticsearch API key, the encoded form Kibana shows. |
| `SEARCH_AWS_SIGV4` | `true` for AWS OpenSearch Service: requests are signed with the `AWS_*` credentials and region. |
| `SEARCH_VERIFY_TLS` | `false` only for self-signed certificates on a private network. Default `true`. |
| `SEARCH_REPLICAS` | Replica shards. Default `0`; use `1` or more on multi-node clusters. |

Then, once, after the API is up:

```shell
docker compose exec api python -m app.scripts.reindex
```

### Elastic Cloud (or any Elasticsearch 8.x / 9.x)

1. Create a deployment, then an API key (Kibana → Stack Management → API keys) with
   permission to manage and write the `docflow-documents` index.
2. Set `SEARCH_URL` to the deployment's Elasticsearch endpoint and `SEARCH_API_KEY` to
   the key's encoded value.

Tested against Elasticsearch 9.1.5 with security on and API-key auth.

### AWS OpenSearch Service

1. Create a domain (OpenSearch 2.x or 3.x). Give the IAM user or role the API runs as
   `es:ESHttp*` on the domain.
2. Set `SEARCH_URL` to the domain endpoint and `SEARCH_AWS_SIGV4=true`. The `AWS_*`
   credentials and `AWS_REGION` the API already uses for S3 sign the requests.

OpenSearch *Serverless* collections aren't supported: they don't allow the
delete-by-query call used when the trash is emptied.

### Self-hosted OpenSearch next to the API

`docker-compose.prod.yml` has an optional OpenSearch service under the `search` profile,
with the security plugin on and no published ports:

```shell
# app/.env
OPENSEARCH_INITIAL_ADMIN_PASSWORD=<strong password>
SEARCH_URL=https://opensearch:9200
SEARCH_USERNAME=admin
SEARCH_PASSWORD=<same password>
SEARCH_VERIFY_TLS=false   # OpenSearch's self-signed certificates, private network only

docker compose -f docker-compose.yml -f docker-compose.prod.yml --profile search up -d
```

Give the host at least 2 GB of free memory for it (1 GB heap).

## API

`GET /v2/search` (bearer token required)

| Param | Meaning |
|-------|---------|
| `q` | Words to look for. Empty lists documents newest first, with the filters applied. |
| `ext` | File extension, e.g. `pdf`. |
| `visibility` | Status, e.g. `private`, `public`, `archived`. |
| `tags` | Comma-separated; a document must have all of them. |
| `limit`, `offset` | Paging; `limit` up to 50. |

```json
{
  "total": 1,
  "results": [
    {
      "document": { "id": "…", "name": "invoice-acme.pdf", "tags": [], "…": "…" },
      "score": 3.1,
      "snippet": "Invoice 2026-118 for Acme Robotics …",
      "name_highlight": null
    }
  ]
}
```

Matches in `snippet` and `name_highlight` are wrapped in U+E000 … U+E001 (private-use
characters that can't occur in normal text), so clients can mark them up without treating
the snippet as HTML.

## Changing the index

The mapping lives in `app/search/index.py`. After changing it, rebuild the index:

```shell
docker compose exec api python -m app.scripts.reindex --recreate
```

Search returns no results while it rebuilds.
