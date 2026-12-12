# Document Sharing in DocFlow

Let's see how sharing happens in Docflow. 🚀

For sharing DocFlow has 3-endpoints:
1) **Share Document Link**: Share document as a link.
2) **Redirect To Share**: Redirects the shared link to the document.
3) **Share Document**: Shares document.

### Share Document Link

- 🎯 Endpoint: 
`POST /v2/share-link/:document`
- ⚙️ Params:
`Path Params=document`
- 📦 Payload:
`
{
  "visits": 1,
  "share_to": [
    ""
  ]
}
`
- 🔐 Authorization:
`Bearer <token>`

➰ cURL:
```shell
curl --location 'localhost:8000/v2/share-link/:document' \
--header 'Content-Type: application/json' \
--header 'Accept: application/json' \
--header 'Authorization: Bearer <token>' \
--data '{
  "visits": 1,
  "share_to": [
    ""
  ]
}'
```

Let's see how this endpoint works, the code for the following endpoint is on [app/api/routes/document_sharing.py](https://github.com/jiisanda/docflow/blob/master/app/api/routes/documents/document_sharing.py)
under `share_link_document()`.

It takes in the following arguments...

```text
document (Union[str, UUID]): The ID or name of the document to be shared.
share_request (SharingRequest): The sharing request containing the details of the sharing operation.
repository (DocumentSharingRepository): The repository for managing document sharing.
auth_repository (AuthRepository): The repository for managing User related queries.
metadata_repository (DocumentMetadataRepository): The repository for managing document metadata.
notify_repository (NotifyRepo): The repository for managing notification
user (TokenData): The token data of the authenticated user.
```

And returns:
```json
{
    "personal_url": "<pre_signed_url>",
    "share_this": {
        "shareable_link": "http://docflow.localhost/?share=<url_id>",
        "visits_left": 5,
        "expires_at": "2026-12-12T15:09:34Z",
        "already_shared": false
    }
}
```

`personal_url` is a presigned S3 URL for the owner. `share_this.shareable_link` is the link to send people: it
opens the DocFlow UI, which signs the visitor in if needed and then opens the file. Each file has one active link
per owner; sharing it again returns the existing link with `already_shared: true` and its settings unchanged.

A link can only be opened by its owner and the people in `share_to` (emails or usernames of DocFlow accounts),
at most `visits` times, and for one hour.

### Open a shared link

- 🎯 Endpoint:
`GET /v2/doc/:url_id/url`
- ⚙️ Params:
`Path Params=url_id`
- 🔐 Authorization:
`Bearer <token>`

➰ cURL:
```shell
curl --location 'localhost:8000/v2/doc/:url_id/url' \
--header 'Accept: application/json' \
--header 'Authorization: Bearer <token>'
```

Counts one visit and returns `{"url": "<presigned url>", "filename": "...", "visits_left": 4}`. The UI calls this
when someone opens a `?share=<url_id>` link, then sends the browser to `url`, which downloads the file under its
real name. Unknown, expired, used-up links and links not shared with the caller all get the same `404`, so the
answer doesn't reveal whether a link exists.

`GET /v2/doc/:url_id` does the same but answers with a redirect to the file. It's only useful for API clients that
send a bearer token: a browser following a link can't send one. 

### Share Document
- 🎯 Endpoint: 
`POST /v2/share/document?document=&notify=true`
- ⚙️ Params:
`document: <str>
notify:true`
- 🔐 Authorization:
`Bearer <token>`

➰ cURL:
```shell
curl --location 'localhost:8000/v2/share/document?document=&notify=true' \
--header 'accept: application/json' \
--header 'Content-Type: application/json' \
--header 'Authorization: Bearer <token>' \
--data '{
  "visits": 1,
  "share_to": [
    ""
  ]
}'
```

The code for the following endpoint can be reviewed from 
[app/api/routes/document_sharing.py](https://github.com/jiisanda/docflow/blob/master/app/api/routes/documents/document_sharing.py)
under `share_document`.

It takes the following argument:

```text
document (Union[str, UUID]): The ID or UUID of the document to be shared.
share_request (SharingRequest): The sharing request containing the recipients and permissions.
notify (bool, optional): Whether to send notifications to the recipients. Defaults to True.
repository (DocumentSharingRepository, optional): The repository for document sharing operations.
document_repo (DocumentRepository, optional): The repository for document operations.
metadata_repo (DocumentMetadataRepository, optional): The repository for document metadata operations.
notify_repo (NotifyRepo, optional): The repository for notification operations.
auth_repo (AuthRepository, optional): The repository for authentication operations.
user (TokenData, optional): The authenticated user.
```

Here, we send a file to users via mail as an attachment, and here it's not mandatory for user to whome we are sharing a
file to have a account on docflow. 

How sharing as attachment works is, we use `tempfile`, a python library for creating a temporary file.
Here is a code snippet of how its done.

```python
# Creating temp file to share
with tempfile.NamedTemporaryFile(delete=True, suffix=extension) as temp:
    temp.write(file)
    temp_path = temp.name

    subject = f"{owner.username} shared a file with you using DocFlow"
    for mails in share_to:
        content = f"""
        Hello {mails}! 
        
        Hope you are well? {owner.username} | {user_mail} shared a file with you as an attachment. 
        
        Regards,
        DocFlow
        """
        mail_service(mail_to=mails, subject=subject, content=content, file_path=temp_path)
```

So for all the mail ids the user enters in `share_to`, `mail_service()` is called.

And this is how mailing in DocFlow works...
***