# Framecraft Studio

A local creator workspace for downloading media, framing Reel covers, removing text from images and video, and editing multilingual thumbnails.

## Open the app

On this Mac, double-click **Open Framecraft.command**. Keep its Terminal window open while using the app. You can also run `./run.sh --open` from this folder, or visit http://127.0.0.1:8427 after running `./run.sh`. Use `./run.sh --port 8428 --open` if port 8427 is busy.

The launcher uses this project’s Python environment when one exists. You can also select an interpreter with `FRAMECRAFT_PYTHON`.

For a standalone install on another Mac, use Python 3.10 or later and run these commands from this folder:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
brew install tesseract ffmpeg gallery-dl deno
./run.sh --open
```

Tesseract provides OCR. Install `tesseract-lang` for more source languages, then select an installed Tesseract code such as `hin` or `eng+hin`. FFmpeg provides format merging and media dimensions. The optional gallery-dl executable provides another route for photo and carousel posts.

## Studio tools

- **Media Downloader.** **Fetch media** prepares a YouTube video or Short, or the photos and videos in an Instagram post, Reel, or carousel. **Fetch thumbnail** retrieves the published cover image from YouTube, Instagram, or Facebook and shows its preview and dimensions. Facebook links open in thumbnail mode. Downloads are limited to 320 MB per request and saved links expire after about an hour.
- **Profile Grid.** A local JPG, PNG or WebP opens as an edge-to-edge Reel cover. The **Profile grid** view lets you drag the photo within the 3:4 crop and pinch or scroll to zoom. **Fit whole image** brings every edge into the grid. **Reel cover** previews the full 1080 × 1920 JPG, including solid black wherever the framing exposes an edge. The chosen grid crop sits in the center of that file. Metricool accepts it through **Upload video thumbnail**. Editing and export run in your browser.
- **Text Remover.** The eraser opens in **Traditional**. Use **Find text**, the search box or the brushes to select the letters to remove. **AI** offers three selections. **Automatic** lets Gemini find all the text and keeps whatever it changed. **Box** (drag rectangles) and **Brush** (paint over letters) can be combined; Gemini's fill is pasted only inside those marks with a thin soft edge, so faces and everything else outside them keep their original pixels. **Undo last mark** removes the most recent box or stroke. In Automatic, preview the image and click **Remove Text** to send it to Gemini 3.1 Flash Image (set `FRAMECRAFT_AI_ERASE_MODEL=gemini-3-pro-image` for the slower Pro model) with a prompt that removes the text, logos and text badges while keeping everything else unchanged. The status shows progress while Gemini works. Framecraft pastes the edits back at the original size. **Process remaining images** starts removal for the rest of a queue. Both modes support comparison and PNG download.
- **Video Text Remover.** Open **Video** in Text Remover and choose a browser-playable MP4, MOV or WebM. Pause on a caption, use **Find text on this frame** or drag a box, and review the highlighted letters. Set each selection’s start and end in seconds. Each mask stays at that position for its interval. For changing captions or moving text, add selections at the new positions and times. Export previews and downloads an H.264 MP4. FFmpeg restores the selected letters locally on each frame and copies compatible audio tracks or converts them to AAC.
- **Thumbnail Redesigner.** Detect individual words or lines, or draw your own boxes. Enter the translated wording in the regions you want to replace. Under Position and type, adjust geometry, color, outline, font, alignment, and rotation. The app sizes the replacement to its original region. Use the included font choices or import a matching TTF, OTF, or WOFF font. Leave a replacement empty to preserve that text, and keep any removal brush strokes clear of content you want to preserve.

The local restoration methods use nearby pixels to reconstruct selected areas. Narrow selections produce the most accurate reconstruction on textured backgrounds. Hidden details have to be inferred.

## Enable AI Restore

For difficult backgrounds, launch Framecraft with a dedicated OpenAI project key in the environment variable `FRAMECRAFT_OPENAI_KEY`. It is read by the local server and never sent to the browser. The default model is `gpt-image-2`. Set `FRAMECRAFT_IMAGE_MODEL` to override it with a compatible masked image-edit model. Select **AI Restore** in the Thumbnail Redesigner. This sends the masked crop and nearby visual context to OpenAI, then composites the restored pixels back at the source size.

[OpenAI image editing documentation](https://developers.openai.com/api/docs/guides/image-generation)

The server binds only to the local machine. Uploaded images and edits live in memory, and temporary media downloads are removed when the local server exits normally.

## Text Remover models and checks

AI removal runs in a background job. Edits from everyone using the server share one first-come, first-served queue, with two Gemini edits at a time by default (`FRAMECRAFT_AI_CONCURRENCY`); the status shows how many edits are ahead, and new edits are refused while 20 are already waiting. When Google answers that it is busy (HTTP 429), the edit retries automatically for up to about two minutes. The browser checks for the result, and **Retry AI removal** reconnects to an interrupted job while the image is still open. The server reads Gemini’s streamed response and uses its final image. After a gateway timeout it retries the same model with a smaller working image and the default output size. Paste-back and PNG export keep the source dimensions. A failed edit shows a reference that matches the timestamp, source filename and failure reason in the server log.

AI mode reads `FRAMECRAFT_GATEWAY_URL` and `FRAMECRAFT_GATEWAY_API_KEY` from the `.env` beside `server.py`. Server environment variables take precedence. Git ignores the private `.env` and includes the blank `.env.example` template.

To use the same gateway on a new machine, transfer your private `.env` to the project folder through a secure channel. To configure it with separate credentials instead, follow these steps from the new checkout.

1. Run `cp .env.example .env`.
2. Set `FRAMECRAFT_GATEWAY_URL` to your org gateway’s HTTPS base URL.
3. Set `FRAMECRAFT_GATEWAY_API_KEY` to your gateway key.

Traditional mode uses high-confidence Tesseract word suggestions on the base installation. For EasyOCR with CRAFT and the Big-LaMa texture model, run `./setup-eraser.sh` once with internet access, then restart Framecraft. Run `./setup-eraser.sh --diffusion` to include Stable Diffusion Inpainting. The setup uses uv, Python 3.11, a separate virtual environment, and local model files. These local models do not require an API key. Existing local model paths can also be supplied through `FRAMECRAFT_LAMA_MODEL` and `FRAMECRAFT_SD_MODEL`; the selected Python environment must have their dependencies installed.

With Google Chrome installed, the default Traditional method is **Photopea · Content-Aware Fill**. Framecraft opens the online editor in a temporary background Chrome session, sends native-resolution crops with the reviewed lettering selected, and uses its Content Aware fill. The same method works for single images, redo, and reviewed batches. Internet access is required to load Photopea. Choose **Automatic** or **Local** for offline restoration.

Automatic restoration measures texture surrounding each selection. It uses local inpainting on smooth areas, LaMa on textured areas when available, and diffusion on detected faces or when you supply a scene description and the model is installed. For hands or buildings, enter a scene description or select Diffusion. Without model weights, the local textured fill samples surrounding high-frequency detail. Inspect fine object boundaries using the comparison slider.

Traditional patches stay inside the reviewed mask. The eraser checks these areas with OCR and, for local and model fills, can retry once using the outermost pixel of that mask. PNG export applies the patches to the original oriented 8-bit pixels and preserves the source ICC profile. The sliders and canvas previews are independent of export. For repeatable tests, run `python -m unittest discover -s tests -v` in the app environment.

## Instagram connection

The downloader reads `FRAMECRAFT_INSTAGRAM_USERNAME`, `FRAMECRAFT_INSTAGRAM_USER_ID` and `FRAMECRAFT_INSTAGRAM_ACCESS_TOKEN` from the project’s private `.env` or the server environment. Copying the private `.env` to a new checkout carries both the Meta connection and the Gemini gateway settings. If you use a separate Instagram cookie session, `FRAMECRAFT_INSTAGRAM_COOKIES` accepts quoted, multiline Netscape-format cookies with a current `sessionid`.

For Instagram media, the downloader looks up the creator automatically. It retrieves the connected account’s media directly and uses Business Discovery for other eligible professional accounts. Carousel children stay in their published order. YouTube downloads use yt-dlp with Deno and FFmpeg. Thumbnail requests fetch image files directly, and Instagram credentials stay scoped to Instagram retrieval.

## Isha Image Gallery

Open **Image gallery** to search Isha’s India English site and its shared English pages. Search uses published captions, alt text, article context, filenames, and locally generated scene labels. The source selector limits results to articles, quotes, videos, site pages, or design assets. Open a result to inspect its dimensions, follow its source page, or download the original.

The catalog and small previews persist in `.gallery/`. Full-resolution files are retrieved from the source when opened or downloaded. On a fresh checkout or after an interrupted import, run `.venv/bin/python gallery_sync.py` from the project folder. Add `--refresh` to recrawl pages and retry unavailable assets. The importer follows public in-scope links and English sitemaps, reads responsive images and embedded article data, and checks the original CDN rendition. Scene tagging uses Apple Vision on macOS with Command Line Tools. **Collection coverage** reports inaccessible pages, broken images and remaining verification work.

## Channel headline redesign

In **Thumbnail Redesigner → AI translate**, upload an English cover or paste a public YouTube video link and choose **Load thumbnail**. Select a language and click **Translate**. Gemini 3.8 Flash on Vertex AI uses the existing gateway (override the model with `FRAMECRAFT_REDESIGN_MODEL`). The first request sends a preview and OCR suggestions for translation and layout. A second sends previews of the original and draft for review. Cleanup, typesetting and PNG export run locally. Protected areas are model estimates: check the wording, faces, lighting and signatures against **Original**. Framecraft measures visible English lettering before removing it. Right-side headlines align right, left-side headlines align left, and central columns stay centered. Adjust the copy, line breaks, alignment, top/left/right margins, maximum height, line gap and word gap in source pixels. The opposite margin limits line width. A blank word gap uses the font’s own spacing. **Apply edits locally** renders from the original; **Match English** restores the measured layout without changing your translation. Neither uses another Vertex call.

For offline editing choose **Manual → Channel headline**. Select the English headline with a box or detect its lines. Supply the translated hook, optional accent phrase and any deliberate line breaks, then render and download the full-size PNG. Hindi uses bundled Vesper Libre Heavy. Marathi, Tamil, Telugu, Kannada, Malayalam and Bangla use Noto Sans. **Line** and **Word** retain the independent type, mask and custom-font controls.

For English headlines on macOS, the detector uses Apple Vision and checks for missed lines with Tesseract. Other supported source OCR languages use Tesseract. The channel layout samples the original inks, fits the translated phrases to the headline panel and preserves surrounding pixels. A local LaMa model improves restoration on textured panels when installed through the eraser setup. Four editable examples are available in the example selector. The 50-pair Channel Tracker study is in `thumbnail-study/pairs.csv`; the corresponding contact sheets show each English thumbnail beside its published translation.
