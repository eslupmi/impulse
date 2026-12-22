## Formating

`Inline code` used for:

  - environment variables (`IMPULSE_API_KEY`)
  - CLI commands (`impulse start`)
  - filenames (`impulse.yml`)
  - config keys (`alertmanager.url`)
  - config values (`true`, `false`)
  - HTTP status codes (`200`, `404`)
  - API endpoints (`/api/v1/incidents`)
  - keyboard symbols (`@`)
  - version numbers (`v1.3.2`)

**Bold text** used for:

  - important terms introduced in the text
  - headers

## Editions

Content is shared by both editions. Mark Enterprise features with the `edition="enterprise"`
attribute ([attr_list](https://python-markdown.github.io/extensions/attr_list/)) or the
`enterprise` admonition: the website
shows them with the **Enterprise** badge and highlights them, Community readers see them too.

Where to put the attribute:

- heading: at the end of the line. The whole section is highlighted, up to the next heading
  of the same or a higher level

    ```markdown
    #### &lt;step&gt;.if {: edition="enterprise" }
    ```

- paragraph: on the line right after it, with the same indentation

    ```markdown
    Any step can have a condition in the `if` key.
    {: edition="enterprise" }
    ```

- list item: on the line right after it, indented like the item text

    ```markdown
    - `if` - step condition
      {: edition="enterprise" }
    ```

- block of several paragraphs, lists or code without a heading of its own (it does not
  appear in the table of contents): an `enterprise` admonition; give its first line an id to
  link to it

    ```markdown
    !!! enterprise ""
        **&lt;step&gt;.if**
        {: #stepif }

        Description, lists, code...
    ```

Table rows cannot be marked: write "(Enterprise)" in the row text instead.

Every Enterprise feature is listed in [editions.md](content/editions.md).
