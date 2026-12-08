"""Workflows to start from, offered while a person has none of their own.

Each works with the machine's default models: the chat model writes, and
both default image models take a starting picture.
"""

import pydantic

import workflow


class Starter(pydantic.BaseModel):
    """A workflow to start from.

    Attributes:
        id: Its id.
        description: What it does, in a sentence.
        workflow: The workflow, to save as one's own.
    """

    id: str
    description: str
    workflow: workflow.WorkflowIn


def _node(
    node_type: str, x: float, y: float, **inputs: workflow.Value
) -> workflow.Node:
    return workflow.Node(
        type=node_type, inputs=inputs, ui=workflow.Position(x=x, y=y)
    )


def _link(node: str, output: str) -> workflow.Link:
    return workflow.Link(from_=node, output=output)


STARTERS = [
    Starter(
        id="prompt_writer",
        description=(
            "A few words become a detailed prompt, written by the chat "
            "model, and then a picture."
        ),
        workflow=workflow.WorkflowIn(
            name="Chat writes the prompt",
            nodes={
                "idea": _node(
                    "lab.text", 0, 40, text="a lighthouse on a quiet winter sea"
                ),
                "writer": _node(
                    "model.chat",
                    340,
                    0,
                    prompt=_link("idea", "text"),
                    instructions=(
                        "Rewrite the idea as one vivid image prompt of at "
                        "most 60 words: subject, setting, light, style. "
                        "Answer with the prompt only."
                    ),
                ),
                "draw": _node(
                    "model.generate_image",
                    700,
                    0,
                    prompt=_link("writer", "text"),
                ),
                "keep": _node(
                    "lab.save_image", 1060, 40, images=_link("draw", "image")
                ),
            },
        ),
    ),
    Starter(
        id="variation",
        description=(
            "A picture you upload, squared and drawn again in the style "
            "you describe."
        ),
        workflow=workflow.WorkflowIn(
            name="Variation of a picture",
            nodes={
                "photo": _node("lab.picture", 0, 0),
                "square": _node(
                    "lab.resize",
                    340,
                    0,
                    image=_link("photo", "image"),
                    width=1024,
                    height=1024,
                ),
                "style": _node(
                    "lab.text",
                    340,
                    360,
                    text="the same scene as a soft watercolour painting",
                ),
                "draw": _node(
                    "model.generate_image",
                    700,
                    0,
                    prompt=_link("style", "text"),
                    init_image=_link("square", "image"),
                    strength=0.6,
                ),
                "keep": _node(
                    "lab.save_image", 1060, 40, images=_link("draw", "image")
                ),
            },
        ),
    ),
    Starter(
        id="classic_nodes",
        description=(
            "Text to image as ComfyUI draws it: a checkpoint, two prompts, "
            "an empty latent, a KSampler and a VAE Decode."
        ),
        workflow=workflow.WorkflowIn(
            name="Text to image (nodes)",
            nodes={
                "checkpoint": _node("sd.load_checkpoint", 0, 0),
                "positive": _node(
                    "sd.encode_prompt",
                    320,
                    0,
                    clip=_link("checkpoint", "clip"),
                    text="a lighthouse on a quiet winter sea, soft light",
                ),
                "negative": _node(
                    "sd.encode_prompt",
                    320,
                    300,
                    clip=_link("checkpoint", "clip"),
                ),
                "latent": _node("sd.empty_latent", 320, 600),
                "sampler": _node(
                    "sd.sampler",
                    640,
                    0,
                    model=_link("checkpoint", "model"),
                    positive=_link("positive", "conditioning"),
                    negative=_link("negative", "conditioning"),
                    latent_image=_link("latent", "latent"),
                ),
                "decode": _node(
                    "sd.vae_decode",
                    960,
                    0,
                    samples=_link("sampler", "latent"),
                    vae=_link("checkpoint", "vae"),
                ),
                "keep": _node(
                    "comfy.save_image", 1280, 0, images=_link("decode", "image")
                ),
            },
        ),
    ),
    Starter(
        id="hires_fix",
        description=(
            "Text to image in two passes, as ComfyUI's hires fix: the "
            "latent enlarged half again, and a second KSampler finishes it."
        ),
        workflow=workflow.WorkflowIn(
            name="Hires fix (nodes)",
            nodes={
                "checkpoint": _node("sd.load_checkpoint", 0, 0),
                "positive": _node(
                    "sd.encode_prompt",
                    320,
                    0,
                    clip=_link("checkpoint", "clip"),
                    text="a lighthouse on a quiet winter sea, fine detail",
                ),
                "negative": _node(
                    "sd.encode_prompt",
                    320,
                    300,
                    clip=_link("checkpoint", "clip"),
                ),
                "latent": _node("sd.empty_latent", 320, 600),
                "sampler": _node(
                    "sd.sampler",
                    640,
                    0,
                    model=_link("checkpoint", "model"),
                    positive=_link("positive", "conditioning"),
                    negative=_link("negative", "conditioning"),
                    latent_image=_link("latent", "latent"),
                ),
                "upscale": _node(
                    "sd.latent_upscale_by",
                    960,
                    0,
                    samples=_link("sampler", "latent"),
                    # Smoother than ComfyUI's nearest-exact, which leaves a
                    # grid where the first pass is kept.
                    upscale_method="bilinear",
                    scale_by=1.5,
                ),
                "finish": _node(
                    "sd.sampler",
                    1280,
                    0,
                    model=_link("checkpoint", "model"),
                    positive=_link("positive", "conditioning"),
                    negative=_link("negative", "conditioning"),
                    latent_image=_link("upscale", "latent"),
                    denoise=0.5,
                ),
                "decode": _node(
                    "sd.vae_decode",
                    1600,
                    0,
                    samples=_link("finish", "latent"),
                    vae=_link("checkpoint", "vae"),
                ),
                "keep": _node(
                    "comfy.save_image", 1920, 0, images=_link("decode", "image")
                ),
            },
        ),
    ),
    Starter(
        id="inpaint",
        description=(
            "A picture repainted where a second, black and white one is "
            "white, as ComfyUI inpaints with Set Latent Noise Mask: upload "
            "both."
        ),
        workflow=workflow.WorkflowIn(
            name="Inpaint (nodes)",
            nodes={
                "checkpoint": _node("sd.load_checkpoint", 0, 0),
                "photo": _node("comfy.load_image", 0, 300),
                "painted": _node("comfy.load_image", 0, 700),
                "positive": _node(
                    "sd.encode_prompt",
                    320,
                    0,
                    clip=_link("checkpoint", "clip"),
                    text="a vase of white tulips",
                ),
                "negative": _node(
                    "sd.encode_prompt",
                    320,
                    300,
                    clip=_link("checkpoint", "clip"),
                ),
                "mask": _node(
                    "comfy.image_to_mask",
                    320,
                    700,
                    image=_link("painted", "image"),
                ),
                "encode": _node(
                    "sd.vae_encode",
                    640,
                    300,
                    pixels=_link("photo", "image"),
                    vae=_link("checkpoint", "vae"),
                ),
                # Rather than VAE Encode (for Inpainting), whose repainted
                # part shows a faint seam: what is kept blends in.
                "masked": _node(
                    "sd.set_latent_noise_mask",
                    640,
                    600,
                    samples=_link("encode", "latent"),
                    mask=_link("mask", "mask"),
                ),
                "sampler": _node(
                    "sd.sampler",
                    960,
                    0,
                    model=_link("checkpoint", "model"),
                    positive=_link("positive", "conditioning"),
                    negative=_link("negative", "conditioning"),
                    latent_image=_link("masked", "latent"),
                    denoise=0.75,
                ),
                "decode": _node(
                    "sd.vae_decode",
                    1280,
                    0,
                    samples=_link("sampler", "latent"),
                    vae=_link("checkpoint", "vae"),
                ),
                "keep": _node(
                    "comfy.save_image", 1600, 0, images=_link("decode", "image")
                ),
            },
        ),
    ),
]
