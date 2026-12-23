# AI Prompt & Metadata Reader

A quick desktop utility for inspecting generated image prompts, made for quick browsing using window's file context menu.

## Features
* **Widows context menu Support:** once enabled  you can simply inspect any image by right clicking on it and clicking `AI Prompt`   
* **Multi-Format Support:** Reads embedded metadata from PNG, JPG, and WebP images.
* **Smart Metadata Parsing:**
  * **A1111** / **Forge** standard parameter blocks parser  (positive prompt, negative prompt, steps, sampler, scheduler, CFG scale, seed, size, model).
  * Graph parser for simple **ComfyUI** image outputs.
  * **JadeUI** image outputs parser. 
* **Directory Crawling & Navigation:** Open any image to automatically scan its folder and step through neighboring images with `◀` / `▶` buttons or arrow keys.
* **Drag-and-Drop Support:** Drag images straight onto the window (automatically brings the window into focus on drag/drop).
* **Both Light and Dark modes.**


## Screenshot
<img width="754" height="578" alt="Screenshot 2026-12-23 160004" src="https://github.com/user-attachments/assets/9f9e4ecc-7312-4158-96ee-d194857c0478" />


## Requirements

* Python 3.10+
* `PyQt6`
* `Pillow`
