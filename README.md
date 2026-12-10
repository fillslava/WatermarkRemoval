# WatermarkRemoval

A local Windows app for cleaning Word documents and reviewing AI-assisted text revisions. Document cleaning works offline. Text revisions can use a local Ollama model or an explicitly enabled cloud provider.

## Open the app

Double-click **Start Watermark.cmd** in this folder. Keep the small launcher window open while using the app. Close that window or press Ctrl+C to stop it. Opening the launcher again reopens the existing app.

1. Choose or drop a `.docx` or `.doc` file, up to 32 MB.
2. Review **Visible marks** and **Metadata**. Checked items will be removed.
3. Choose **Save cleaned copy**. Your browser downloads `filename.cleaned.docx`. The original is never overwritten by the app.

Requires Python 3.10 or later; no Python packages. Cleaning needs no subscription or API keys. The launcher can also use the Python runtime bundled with Codex when available. Older binary `.doc` files additionally need Microsoft Word installed. Word converts a temporary copy to `.docx`; conversion can affect layout. Without Word, save `.doc` as `.docx` in Word or LibreOffice first. Output is always `.docx`.

## Revise text

1. Choose **Revise text**, then select a Word document.
2. Select an engine and, optionally, a model. Codex is the initial choice. Cloud processing is off until you check **Allow cloud processing for this document**.
3. Select editable paragraphs and describe the desired tone. Optionally add a writing sample and phrases that must stay exact.
4. Generate suggestions. The original Word file is not modified. A progress indicator and cancellation control are available.
5. Compare each original with its suggestion. Expand **Show word changes**, edit the suggestion if needed, then **Check & accept** or **Keep original**. All suggestions begin unaccepted.
6. Save a separate `filename.revised.docx` containing only accepted paragraphs. Watermark and metadata cleanup is separate: enable **Also apply selected removals** to combine it with revision.

Numbers (including numeric dates and times), numeric bracketed citations, URLs, email addresses and user-protected phrases are checked before acceptance and again during export. A changed protected value blocks export until restored. These checks do not establish factual or semantic equivalence: review written month names, other names, meaning, references and qualifications yourself. Revisions improve clarity and voice; no detector score or bypass is promised.

Paragraph and table-cell formatting stays in the Word archive. The revision engine edits ordinary body paragraphs with uniform run formatting. Paragraphs containing links, fields, bookmarks, comments, tracked changes, equations, images, tabs, line breaks or mixed inline formatting are shown as preserved. Headers, footers, text boxes and embedded files are outside text revision. Unsupported content is never silently flattened. Wording changes can change page breaks. Up to 100 paragraphs / 30,000 characters can be revised per run; individual paragraphs are limited to 6,000 original characters. Long selections are sent in batches, and all batches must validate before review becomes available.

## Revision engines and privacy

| Engine | Processing | Setup |
| --- | --- | --- |
| Codex CLI | Cloud through your Codex sign-in | Install the native `codex` CLI and run `codex login`. Leave Model blank for its default. |
| Claude CLI | Cloud through your Claude CLI account/provider | Install native Claude Code and run `claude auth login`. Invoked using `claude -p`. |
| Ollama on this computer | Local | Run Ollama and install a **text-generation** model. Refresh engines to see available local models. Embedding models do not appear. |
| Ollama Cloud via connector | Cloud through local Ollama | Sign in using `ollama signin`, add a cloud model in Ollama, and enter/select its model name. |
| Ollama Cloud direct API | Cloud at `ollama.com` | Set `OLLAMA_API_KEY` in the app server environment before launching it. Select Direct API and enter the cloud model ID. No keys go into the browser. |

The Ollama endpoint is fixed to `127.0.0.1:11434`; remote host settings are not inherited. Local mode checks model metadata and rejects cloud models, including aliases. Cloud processing must be enabled for each loaded document. The outbound request contains only the selected paragraphs, editing instructions, protected phrases and optional writing sample. The original Word archive, metadata and unselected paragraphs are not submitted by the app. Do not use cloud mode if all inference must remain on your computer. Cloud providers' billing, retention and usage policies apply.

CLI prompts are piped through stdin rather than command-line arguments. Codex runs in a temporary folder with read-only sandboxing, ephemeral sessions, user config ignored, and shell/browser/MCP-app/plugin/hook/memory features disabled. Authentication remains with Codex. Claude runs without session persistence, tools, hooks, external MCP servers or customizations, while retaining its normal authentication. The app does not alter global CLI configuration or store credentials. CLI-native operational logs and provider-side records are controlled by those tools and services; ephemeral mode is not a provider retention guarantee. Temporary schema and Codex result files are deleted after each invocation. App document and revision state is memory-only and cleared after 45 minutes of inactivity or when the file is changed or the server stops.

If an engine is missing, unauthenticated, over quota, returns invalid JSON, changes paragraph IDs or times out, the original remains intact. Use a smaller selection, sign in through the provider's own CLI, or choose another model. Individual model calls have a four-minute timeout. There is no automatic cloud fallback.

## What the app detects

- Named Word watermarks, including VML shapes and DrawingML objects. Alternate modern/fallback representations are removed together.
- Behind-text and header/footer images and shapes, presented for review. Ordinary body images can be included with the checkbox.
- Standalone credits such as “Generated by Claude”, “Created with ChatGPT” or “Powered by OpenAI”. Mentions within normal prose are kept.
- Core author, modification, date and revision properties, plus application, company, manager, template and editing-time properties.
- Optional descriptive and custom properties. These start unselected because document fields may use them.

Only named watermarks, generator credits and identifying properties are preselected. Inspection does not prove a document was created by any particular AI tool. This app makes no claim to detect or erase an invisible AI text watermark.

## Preservation and limits

The cleaner edits selected XML nodes inside the Word archive. Untouched archive members are copied with identical contents. Formatting, section breaks, body prose, images, comments, tracked changes and embedded files remain unless the corresponding visible item is selected or a supported text revision is accepted. Paragraphs containing removed credits remain as blank paragraphs to retain their layout and section properties.

A mark baked into a photograph cannot be separated: selecting it removes the whole image object. Removed image objects may leave an unused media file in the archive; the app removes the visible object, not embedded media bytes. Names in comments, tracked changes, body text, embedded objects, archive timestamps or image EXIF are outside the metadata cleanup scope. It is not a complete privacy sanitizer. Word may write new properties when the cleaned file is saved again.

Password-protected, digitally signed and macro-enabled files are rejected. Save a regular unlocked, unsigned `.docx` copy first. Legacy `.doc` conversion opens only a temporary copy read-only, disables macros and link updates, and runs locally.

Files are held in memory and discarded when replaced or when the server stops. Sessions expire automatically after 45 minutes of inactivity. A small bounded cache supports a few browser tabs; choosing many files may expire older tabs. Legacy conversion uses a temporary folder which is removed afterward. File names and document contents are not written to logs. The server listens only on `127.0.0.1`, checks request origin and host, requires a session token for changes, and uses no external assets.

## Development and verification

Run `python -m unittest discover -s tests -v` for document-preservation and local-API tests. Start the app with `python app.py --no-browser` or choose a port with `--port 8766`.

The test suite covers archive preservation, VML and DrawingML watermarks, metadata, revision scope, formatting preservation, protected values, malformed model output, cloud opt-in, local/cloud model separation, isolated CLI invocation, cancellation and reviewed-only export. Live provider checks use synthetic text, never personal documents. Real documents can contain custom constructions not recognized by these rules. Review selections and check the exported copy in Word.

Connector references: [Codex non-interactive commands](https://learn.chatgpt.com/docs/developer-commands#codex-exec), [Claude CLI reference](https://code.claude.com/docs/en/cli-reference), [Ollama Cloud](https://docs.ollama.com/cloud).
