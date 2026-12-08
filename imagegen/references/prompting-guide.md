# Image prompting guide (Nano Banana 2.1, Nano Banana 2, Nano Banana Pro)

Synthesized on 2026-12-08 from Google's documentation and from hands-on tests by independent writers. Sources are listed at the end and cited as [n]. Expert tests mostly use one to four runs each, so treat their findings as good leads, not laws.

**Contents:** [0 Rules](#0-the-ten-rules) · [1 What you can control](#1-what-you-can-control-through-this-skill) · [2 Prompt structure](#2-prompt-structure) · [3 Photorealism](#3-photographic-control) · [4 Text](#4-text-in-images) · [5 Design and infographics](#5-design-layout-and-infographics) · [6 Editing](#6-editing) · [7 References](#7-reference-images-and-consistency) · [8 Templates](#8-templates) · [9 Failures and fixes](#9-failure-modes-and-fixes) · [10 Check the result](#10-check-the-result) · [11 Pollinations](#11-prompting-the-pollinations-fallback) · [Sources](#sources)

## 0. The ten rules

1. **Describe a scene in sentences, not a pile of tags.** The models reason about the prompt before drawing [1][2].
2. **Start with the operation:** Create, Edit, Replace, Restyle, Translate [2].
3. **Be specific** about subject, material, light and composition. Whatever you leave blank, the model fills in [1][2].
4. **State the purpose and audience** ("a logo for a high-end minimalist skincare brand") [1].
5. **Describe what you want, not what you don't.** "An empty street", not "no cars" [1][2]. Exception: short exclusions such as "no additional text" or "no watermark" do work [11][13].
6. **Quote every word that must appear** in the image, and describe its type style and position [2][3][4].
7. **Use camera and lighting language** to control the look [1][2][3].
8. **In edits, say what must stay the same**, then the one change [1][2][11].
9. **Iterate on the best image** instead of rewriting from zero [1][3], but keep chains short (see section 6).
10. **Check the output** for spelling, facts, invented text, colors and counts before you hand it over [3][5].

## 1. What you can control through this skill

Antigravity's `generate_image` tool takes only a **prompt**, an **aspect ratio** (1:1, 2:3, 3:2, 3:4, 4:3, 9:16, 16:9) and **reference image paths**. So:

- Resolution, thinking level, search grounding and system prompts are API features [1] that this skill cannot set. Observed output is about 1K (1024×1024, 1376×768, 1200×896, 896×1200).
- Which Nano Banana model serves the tool is not reported. Write prompts that work on all of them.
- For current facts (prices, weather, scores, recent products), look them up first and write the values into the prompt. Don't count on the model searching.
- For ratios outside the list (4:5, 21:9, 8:1), generate the nearest one with spare margin and crop.
- Every run is a new conversation. The model remembers nothing: pass the earlier image with `--ref` and restate what matters.
- All outputs carry an invisible SynthID watermark [1].

The family, for when you use the API or another app:

| Model | API id | Best at | Notes |
|---|---|---|---|
| Nano Banana 2.1 | `gemini-nano-banana-2.1` | Default choice; edits, consistency, infographics | Google's own rater scores put it above 2 and Pro [5]. 1K/2K/4K. |
| Nano Banana 2 | `gemini-3.1-flash-image` | Previous workhorse | Deprecated in favour of 2.1 [12]. Adds 512px. Invents more background labels than 2.1 [12]. |
| Nano Banana Pro | `gemini-3-pro-image` | Dense or tiny typography, complex briefs | Thinks harder; best micro-text in one test (7/8 vs 5/8 for 2.1) [13]. Pushes surreal prompts toward realism [7]. |

Reference capacity in the API: 14 images. 2.1 and 2 hold up to 4 characters and 10 objects; Pro up to 6 objects, 5 characters and 3 style images [1].

## 2. Prompt structure

**Text to image** [2][3]:

```
[Operation + image type and purpose]. [Subject, with materials and details], [action],
in [place, time of day]. [Composition: shot size, angle, where things sit, empty space].
[Lighting]. [Style / medium / camera]. [Color palette]. [Exact text and typography].
[Constraints].
```

You do not need every slot. A short prompt works for loose exploration; add detail wherever you care about the result [6].

**With references** [2]: `[what each image is] + [how to use it] + [the new scene]`.

**Complex scenes:** build in order: "First the background... Then in the foreground... Finally, on top..." [1]

**Many hard constraints:** a Markdown list works well, and capitalised `MUST` raises adherence in one practitioner's extensive tests [8][7]. Use it for the few rules that really are hard:

```
Create a product photo of three ceramic mugs.
The image MUST follow ALL of these rules:
- Left mug: matte black. Middle mug: #D9A17C glaze. Right mug: white with one cobalt stripe.
- All handles point right.
- Neutral diffuse daylight, plain linen tabletop.
- No text anywhere.
```

Hex codes are a good way to ask for exact colors [7][8] (still verify: exact product color can drift [14]). JSON-structured descriptions also work for very detailed subjects [8].

**Quality words:** drop "4k, masterpiece, trending on ArtStation" [9][11]. Naming a real-world context does help ("a Pulitzer-winning newspaper cover photo", "an editorial portrait for a design magazine") because it implies composition and finish [8][9].

## 3. Photographic control

| Lever | Say things like |
|---|---|
| Shot size | extreme close-up, medium three-quarter, wide establishing shot [3] |
| Angle | eye level, low angle, top-down flat lay, aerial [2] |
| Lens and focus | 85mm at f/2, shallow depth of field; 24mm wide-angle; macro; f/8 for products [2][9] |
| Light | soft window light from the left; golden-hour backlight with long shadows; high-contrast chiaroscuro [2] |
| Camera character | medium-format; Fujifilm color; GoPro distortion; disposable camera with direct flash [2] |
| Film and grade | Portra 400; 1980s color film with grain; muted teal grade [2][9] |
| Material | navy tweed, brushed aluminum, matte ceramic, rough travertine [2][10] |

- A named lens and light source beats "professional photo" [10][11].
- **Describe what light does, not the equipment.** "A softbox" once put a softbox in the frame; "soft diffused light from the upper right with a gentle rim highlight" did not [11]. Google's own examples name studio setups [1][2], so if gear shows up, rewrite as effect.
- **To avoid plastic skin:** "natural skin texture with visible pores, not airbrushed", faint asymmetry, flyaway hairs, a lived-in setting [9][11].
- **For deliberately unpolished shots:** candid smartphone photo, slight grain, mixed indoor light, documentary still [9].

## 4. Text in images

- Put exact words in quotes: `"FRESH AT 7AM"` [2][4][11].
- Describe the type: "heavy condensed sans-serif", "hand-lettered chalk", or name a font [2][7].
- Give each string a position and a size rank: headline top third, price lower right, fine print bottom edge.
- **Settle the copy before you generate.** Write the final wording yourself; don't ask the model to invent and render it in one step [1][2].
- Add "no additional text beyond these strings" for clean layouts [11]. Also describe backgrounds as blank ("a plain brick wall with nothing written on it"), a tip its author had not yet tested [12].
- Keep strings short and few. Small text, long paragraphs and background text are the weak spots [5][14].
- Translation: write in any language and name the target language; for exact phrasing, supply the translated string in quotes [4]. Have a native reader check [10][3].
- Proofread punctuation, dates and addresses, not only spelling [12][14].

## 5. Design, layout and infographics

- Name the artifact and its job: "a 3:4 event poster", "a landing page hero with room for copy on the left".
- **Ask for empty space** explicitly: "generous negative space on the left for a headline" [1][11].
- Posters may come back as a mockup on a wall. Say "full-bleed flat artwork, no mockup" [11].
- Name a design language rather than adjectives: "Neo-Swiss brutalist sports poster", "1970s travel poster, thin cream border" [15].
- Give palette as hex values plus roles (background, text, accent) [7].
- For diagrams, give the real data and the structure (timeline, flowchart, three panels) [4]. Say "scientifically accurate" [3], then **verify every fact and number**; infographic factuality is the weakest official score [5].
- Industry formats (a "us vs them" ad, a fake review card) are not understood by name. Describe the layout block by block [10].
- Precise placement is unreliable; one test placed fewer than half of objects inside target boxes [13]. Describe relations ("bottle left of the glass") and check left/right [5].
- **Grids:** "a 2x2 contiguous grid of four distinct variations" gives comparisons or sprite-like sets in one call [7][4]. Each panel gets a quarter of the pixels, so use it to explore, then regenerate the winner alone.

## 6. Editing

Pass the source with `--ref`. Prompt about the change and what is protected.

**Targeted edit** [1]:

```
Using the provided image, change only the [element] to [new description]. Keep everything
else exactly the same: [face, hair, pose, product, label text], composition, camera angle,
lighting direction and color grade.
```

**Add / remove** [1]: `Using the provided image of [subject], [add|remove] [element]. It should [match the light, perspective, scale].`

**Restyle** [1]: `Transform the provided photo of [subject] into [art style]. Preserve the composition; render it with [stylistic traits].`

**Big changes** (day to night, new background) look pasted-on unless you add: "match light direction, color temperature, cast shadows and rim light to the new environment" [9].

**Sketch to final** [1]: `Turn this rough sketch of a [subject] into a [finish]. Keep [features] from the sketch and add [materials].`

**Masks:** there is no mask parameter. Describe the region in words, or paint it on a copy of the image (solid red, say) and pass that: "Replace the area painted red with [X] and remove every trace of red paint" [10][13]. Masks improved edit scores in one test, but they are soft guidance and nearby pixels get regenerated [13].

**Drift:** each pass redraws the image. After eight chained edits one test measured heavy drift and a magenta cast [13]. So: group related changes into one pass, go back to the best earlier file instead of editing the latest one forever, and stop after about three or four passes.

**If the "edit" returns a brand-new composition,** the source was probably not attached [12]. **If the old pose will not budge,** that is a known limitation [5]: describe the new pose in full, or generate afresh with the subject as a reference.

## 7. Reference images and consistency

- **Give each image a job, in `--ref` order:** "Image 1 is the character, image 2 the jacket, image 3 the art style" [3][4].
- **Name characters** and reuse the name [4]. Restate three to five anchor traits every time: "Mia: short auburn hair, freckles, round green glasses, denim jacket" [9].
- **Make a character sheet first** (front, three-quarter, side on a neutral background), then reference it [9][1].
- **Describe critical details** (face, logo) even though the image is attached [1].
- **Say how much to borrow.** Left alone, the model may clone a reference's layout: "Use the attached image only for brand colors and product design. Do not copy its layout or composition." [10]
- Check small asymmetric features (an earring switched ears in one test [13]) and exact product colors (a grey mic came out black [14]).
- Combining two references through this skill kept the scene of one intact and moved the object from the other into it, but smoothed away most of the object's surface marks (one test, 2026-12-08). If texture matters, say so: "keep every speckle and scratch from image 1".

## 8. Templates

Replace the brackets. All follow [1] unless noted.

**Photorealistic scene**
```
A photorealistic [shot type] of [subject] in [setting]. [Light]. Shot from [angle] with a [lens].
```
Example [11]: "A photorealistic close-up portrait of a woman in her late fifties with silver-streaked curly hair, laughing mid-sentence at a kitchen table in morning light. Soft window light from the left, visible skin texture, fine laugh lines, a few freckles. Eye level, 85mm lens at f/2, shallow depth of field, warm natural color grade."

**Product shot** [1][10][11]
```
A studio product photograph of [product, materials, finish] on [surface]. [Light as an effect].
[Angle] to show [feature]. [Backdrop color]. Sharp focus on [detail], generous negative space
on the [side] for copy. No text.
```

**Poster or ad with text** [10][11]
```
Create a [format] for [brand] with [background]. Top: large [type style] headline reading "[HEADLINE]".
Below, smaller: "[SUBHEAD]". [Imagery and where it sits]. Palette: [colors]. Full-bleed flat
artwork, no mockup, no additional text.
```

**Logo**
```
Create a [style] logo for [business and positioning] with the text "[NAME]" in [type style].
[Symbol idea]. [Color scheme]. Flat vector look on a plain white background.
```

**Sticker, icon, illustration**
```
A [style] illustration of [subject] [doing what]. [Line weight, shading]. [Palette].
Plain white background.
```
Transparent backgrounds are not available: ask for a flat solid color and remove it afterwards.

**Minimal background for overlays**
```
A minimalist composition with a single [subject] in the [position]. Vast empty [color] background,
soft subtle light.
```

**Infographic**
```
Create a [aspect] infographic titled "[TITLE]" explaining [topic] for [audience].
[N] steps, left to right, each with a simple icon and the label: "[1]", "[2]", "[3]".
[Visual theme, palette]. No other text.
```

**Social / UGC** [10]
```
A candid smartphone photo of [person, wardrobe] in [setting] holding [product] toward the camera.
Slight grain, natural mixed light, unposed expression.
```

**Comic or storyboard** [1]
```
Make a [N]-panel [comic|storyboard] in [style]. Character: [name + anchor traits].
Panel 1: [shot, action, "dialogue"]. Panel 2: ...
```

## 9. Failure modes and fixes

| Symptom | Fix |
|---|---|
| Generic, stock-photo look | Add lens, light direction, materials, an imperfect lived-in setting [9][11] |
| Waxy skin | Ask for visible pores and natural texture [9][11] |
| Studio gear in the frame | Describe the effect of the light [11] |
| Gibberish or invented labels | "No additional text"; describe surfaces as blank; keep text off small background objects [11][12][14] |
| Misspelled or blurry small text | Fewer, larger, shorter strings; give each its own line [5] |
| Surreal idea comes out too realistic | Name the medium firmly ("flat gouache illustration"); say the impossibility is intended [7] |
| Wrong object count or left/right swap | Numbered list with positions; regenerate [5][7] |
| Edit changes too much | "Change only X. Keep everything else exactly the same:" plus a list [1][13] |
| Face drifts | Reference image + name + anchor traits; fewer chained edits [9][13] |
| Mangled hands | Describe the grip ("five fingers wrapped around the bottle") [11] |
| Refusal (real people, branded characters) | Describe an original person or character. Do not try to evade safety rules [9] |
| Crowds with smeared faces | Keep important faces large and near [9] |

## 10. Check the result

Open the image and check, against the request:
1. Subject, count, positions, left/right.
2. Every letter and number, including punctuation and dates; no extra text anywhere.
3. Facts in diagrams and charts.
4. Hands, faces, reflections.
5. Brand colors, logos, product details.
6. Crop and empty space fit the intended use.

If it misses, change **one thing** and run again, so you know what caused the difference.

## 11. Prompting the Pollinations fallback

The free Pollinations endpoint runs a much smaller model (`sana`), at no more than 768×768 pixels of area, with a corner logo. Advice from the Nano Banana sections does not all carry over (these are working assumptions from a small number of test images, not documented behaviour):

- One clear subject, one or two sentences, most important words first.
- Concrete visual terms: subject, setting, light, style.
- **Leave out readable text, exact counts and layouts.** In a test on 2026-12-08 a requested sign reading "Crème & Co 100%" came out as gibberish, and "green hills" became blue peaks.
- It accepts no reference images, so it cannot edit.
- Limits (size, one image per 45 s) are documented [16]. Do not send anything private: images are served with public, year-long cache headers (seen on 2026-12-08).

## Sources

Official (Google)
1. Gemini API, Nano Banana image generation: https://aistudio.google.com/docs/image-generation
2. Google Cloud, The ultimate Nano Banana prompting guide (2026-03): https://cloud.google.com/blog/products/ai-machine-learning/ultimate-prompting-guide-for-nano-banana
3. Google, 7 tips to get the most out of Nano Banana Pro: https://blog.google/products-and-platforms/products/gemini/prompting-tips-nano-banana-pro/
4. Google DeepMind, prompt guide: https://deepmind.google/models/gemini-image/prompt-guide/
5. Google DeepMind, Nano Banana 2.1 model card (2026-10): https://deepmind.google/models/model-cards/nano-banana-2-1/
6. Google, Build with Nano Banana 2: https://blog.google/innovation-and-ai/technology/developers-tools/build-with-nano-banana-2/
15. Google DeepMind, Nano Banana 2.1 page and example prompts: https://deepmind.google/models/gemini-image/flash/

Practitioners and independent tests
7. Max Woolf, Nano Banana Pro is the best AI image generator, with caveats: https://minimaxir.com/2025/12/nano-banana-pro/
8. Max Woolf, Nano Banana can be prompt engineered (original model): https://minimaxir.com/2025/11/nano-banana-prompts/
9. Adpharm, working prompt guide for Pro and 2: https://www.theadpharm.com/insights/nano-banana-pro-and-2-prompt-guide.md
10. Sartorius Media (14 ad formats, Nano Banana 2): https://read.sartoriusmedia.com/p/nano-banana-2-is-here-and-i-abandoned-all-client-work-to-test-it · fal.ai (2.1 vs 2, mask edits): https://fal.ai/learn/devs/nano-banana-2-1-vs-nano-banana-2 · Cyril Drouin (production use): https://cyrildrouin.substack.com/p/prompt-nano-banana-like-a-creative
11. each::labs, Nano Banana 2.1 on ad briefs: https://www.eachlabs.ai/blog/nano-banana-2-1-review-tested-prompts
12. MuseSpark, 2.1 vs 2: https://musespark.ai/blog/nano-banana-2-1-review
13. Quantslant, 2.1 benchmarks (masks, drift, layout): https://quantslant.com/nano-banana-2-1-review-price-guide/
14. Robby J, seven 2.1 tests: https://automatewithrobby.fyi/blog/i-tried-nano-banana-2-1-and-heres-what-happened.html

Fallback service
16. Pollinations Classic API docs: https://github.com/pollinations/pollinations/blob/master/APIDOCS.md
