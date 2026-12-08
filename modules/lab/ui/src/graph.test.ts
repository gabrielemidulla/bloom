import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {test} from 'node:test';

import type {Loras, NodeType, Painter, WorkflowIn} from './api/index.ts';
import {
  addNode,
  arrange,
  connect,
  drawnAspect,
  duplicate,
  inputsOf,
  LEGEND,
  limits,
  loraOffer,
  makeRoom,
  move,
  order,
  outputType,
  role,
  refusal,
  removeNodes,
  setInput,
  setPicturesHidden,
  source,
  supported,
  templateFields,
  toClassic,
  unconvertible,
  wires,
} from './graph.ts';

// The Lab's own node types, as `/node-types` serves them: a Python test
// holds this copy to the server's.
const SERVED = new Map<string, NodeType>(
  (
    JSON.parse(
      readFileSync(
        new URL('testdata/node-types.json', import.meta.url),
        'utf8',
      ),
    ) as NodeType[]
  ).map(type => [type.type, type]),
);

const TYPES = new Map<string, NodeType>(
  [
    {
      type: 'lab.text',
      title: 'Text',
      category: 'Text',
      description: '',
      inputs: [{name: 'text', label: 'Text', required: true}],
      outputs: [{name: 'text', label: 'Text', type: 'text'}],
    },
    {
      type: 'lab.template',
      title: 'Template',
      category: 'Text',
      description: '',
      inputs: [{name: 'template', label: 'Template', required: true}],
      outputs: [{name: 'text', label: 'Text', type: 'text'}],
      template_fields: true,
    },
    {
      type: 'lab.seed',
      title: 'Seed',
      category: 'Numbers',
      description: '',
      inputs: [{name: 'seed', label: 'Seed'}],
      outputs: [{name: 'seed', label: 'Seed', type: 'number'}],
    },
    {
      type: 'model.chat',
      title: 'Chat',
      category: 'Models',
      description: '',
      inputs: [{name: 'prompt', label: 'Prompt', type: 'text'}],
      outputs: [{name: 'text', label: 'Answer', type: 'text'}],
    },
    {
      type: 'model.generate_image',
      title: 'Generate image',
      category: 'Models',
      description: '',
      inputs: [
        {name: 'prompt', label: 'Prompt', type: 'text'},
        {
          name: 'init_image',
          label: 'Starting picture',
          type: 'image',
          feature: 'init_image',
        },
        {
          name: 'reference_2',
          label: 'Reference 2',
          type: 'image',
          feature: 'ref_images',
        },
      ],
      outputs: [{name: 'image', label: 'Picture', type: 'image'}],
    },
  ].map(type => [type.type, type as NodeType]),
);

const DOC: WorkflowIn = {
  name: 'Test',
  nodes: {
    idea: {type: 'lab.text', inputs: {text: 'a fox'}},
    ask: {
      type: 'model.chat',
      inputs: {prompt: {from: 'idea', output: 'text'}},
    },
    draw: {
      type: 'model.generate_image',
      inputs: {prompt: {from: 'ask', output: 'text'}},
    },
    seed: {type: 'lab.seed'},
    again: {type: 'model.chat'},
  },
};

void test('a template names each field once, in order', () => {
  assert.deepEqual(templateFields('{a} and {b}, {a} {Bad}'), ['a', 'b']);
  const node = {type: 'lab.template', inputs: {template: 'A {subject}'}};
  const names = inputsOf(node, TYPES.get('lab.template')!).map(i => i.name);
  assert.deepEqual(names, ['template', 'subject']);
});

void test('connections keep their types, and numbers feed text', () => {
  const wire = {from: 'idea', output: 'text', to: 'draw', input: 'init_image'};
  assert.equal(
    refusal(DOC, TYPES, wire),
    'Starting picture takes a picture, not text.',
  );
  assert.equal(
    refusal(DOC, TYPES, {
      from: 'seed',
      output: 'seed',
      to: 'ask',
      input: 'prompt',
    }),
    null,
  );
});

void test('a connection that would make a loop is refused', () => {
  const doc = connect(DOC, {
    from: 'ask',
    output: 'text',
    to: 'again',
    input: 'prompt',
  });
  const loop = {from: 'again', output: 'text', to: 'ask', input: 'prompt'};
  assert.equal(refusal(doc, TYPES, loop), 'That would make a loop.');
  const self = {from: 'ask', output: 'text', to: 'ask', input: 'prompt'};
  assert.equal(refusal(DOC, TYPES, self), 'That would make a loop.');
});

void test('a field, a sole socket, cannot be connected', () => {
  const wire = {from: 'idea', output: 'text', to: 'seed', input: 'seed'};
  assert.equal(refusal(DOC, TYPES, wire), 'That input cannot be connected.');
});

void test('connecting replaces what an input had', () => {
  const next = connect(DOC, {
    from: 'seed',
    output: 'seed',
    to: 'ask',
    input: 'prompt',
  });
  assert.deepEqual(next.nodes!.ask.inputs!.prompt, {
    from: 'seed',
    output: 'seed',
  });
  assert.equal(wires(next).length, 2);
  assert.equal(wires(DOC).length, 2);
});

void test('removing a node removes the links from it', () => {
  const next = removeNodes(DOC, ['ask']);
  assert.deepEqual(Object.keys(next.nodes!), ['idea', 'draw', 'seed', 'again']);
  assert.deepEqual(next.nodes!.draw.inputs, {});
});

void test('new nodes get free names', () => {
  const [once, first] = addNode(DOC, TYPES.get('model.chat')!, {x: 1.4, y: 2});
  const [, second] = addNode(once, TYPES.get('model.chat')!, {x: 0, y: 0});
  assert.equal(first, 'chat');
  assert.equal(second, 'chat_2');
  assert.deepEqual(once.nodes!.chat.ui, {x: 1, y: 2});
  const [copied, copy] = duplicate(DOC, 'idea');
  assert.equal(copy, 'text');
  assert.deepEqual(copied.nodes!.text.inputs, {text: 'a fox'});
});

void test('model features show only where the model takes them', () => {
  const [, init, second] = TYPES.get('model.generate_image')!.inputs!;
  const painter = {init_image: true, ref_images: 1} as Painter;
  assert.equal(supported(init, painter), true);
  assert.equal(supported(second, painter), false);
  assert.equal(supported(init, null), false);
});

void test('steps are listed in the order a run takes them', () => {
  const later: WorkflowIn = {
    name: 'Later',
    nodes: {
      draw: {
        type: 'model.generate_image',
        inputs: {
          seed: {from: 'seed', output: 'seed'},
          prompt: {from: 'ask', output: 'text'},
        },
      },
      ask: {
        type: 'model.chat',
        inputs: {prompt: {from: 'idea', output: 'text'}},
        ui: {x: 300, y: 0},
      },
      idea: {type: 'lab.text', ui: {x: 0, y: 0}},
      seed: {type: 'lab.seed', ui: {x: 0, y: 200}},
    },
  };
  assert.deepEqual(order(later), ['idea', 'seed', 'ask', 'draw']);
});

void test('converted steps read as ComfyUI’s', () => {
  const doc = toClassic(
    {
      name: 'Test',
      nodes: {
        draw: {type: 'model.generate_image', ui: {x: 400, y: 0}},
        keep: {
          type: 'lab.save_image',
          inputs: {images: {from: 'draw', output: 'image'}},
          ui: {x: 100, y: 0},
        },
      },
    },
    'draw',
    TYPES,
  );
  assert.deepEqual(order(doc), [
    'draw_checkpoint',
    'draw_positive',
    'draw_negative',
    'draw_latent',
    'draw_sampler',
    'draw',
    'keep',
  ]);
});

void test('nodes in a column stack as measured, a gap apart', () => {
  const doc: WorkflowIn = {
    name: 'Test',
    nodes: {
      low: {type: 'lab.text', ui: {x: 0, y: 300}},
      top: {type: 'lab.text', ui: {x: 0, y: 10}},
      beside: {type: 'lab.text', ui: {x: 340, y: 10}},
      other: {type: 'lab.text', ui: {x: 0, y: 40}},
    },
  };
  const next = arrange(
    doc,
    new Map([
      ['low', 100],
      ['top', 420],
      ['beside', 50],
    ]),
    24,
  );
  assert.deepEqual(next.nodes!.top.ui, {x: 0, y: 10});
  assert.deepEqual(next.nodes!.low.ui, {x: 0, y: 454});
  assert.deepEqual(next.nodes!.beside.ui, {x: 340, y: 10});
  // Only the nodes measured move.
  assert.deepEqual(next.nodes!.other.ui, {x: 0, y: 40});
});

void test('the nodes below a failed node make room for what it says', () => {
  const doc: WorkflowIn = {
    name: 'Test',
    nodes: {
      failed: {type: 'lab.text', ui: {x: 0, y: 0}},
      under: {type: 'lab.text', ui: {x: 20, y: 150}},
      under_that: {type: 'lab.text', ui: {x: 0, y: 300}},
      far: {type: 'lab.text', ui: {x: 0, y: 900}},
      beside: {type: 'lab.text', ui: {x: 300, y: 100}},
      above: {type: 'lab.text', ui: {x: 0, y: -400}},
    },
  };
  const heights = new Map([
    ['failed', 260],
    ['under', 200],
    ['under_that', 100],
    ['far', 100],
    ['beside', 100],
    ['above', 380],
  ]);

  const places = makeRoom(doc, heights, new Set(['failed']), 288, 32);

  assert.deepEqual(places.get('failed'), {x: 0, y: 0});
  assert.deepEqual(places.get('under'), {x: 20, y: 292});
  // Pushed by the node pushed above it.
  assert.deepEqual(places.get('under_that'), {x: 0, y: 524});
  assert.deepEqual(places.get('far'), {x: 0, y: 900});
  assert.deepEqual(places.get('beside'), {x: 300, y: 100});
  assert.deepEqual(places.get('above'), {x: 0, y: -400});
  // Nothing failed, nothing moves.
  const still = makeRoom(doc, heights, new Set(), 288, 32);
  assert.deepEqual(still.get('under'), {x: 20, y: 150});
});

void test('model settings take the painter’s ranges', () => {
  const steps = {name: 'steps', label: 'Steps', feature: 'steps'};
  const painter = {max_steps: 8, max_cfg_scale: 4} as Painter;
  assert.deepEqual(limits(steps, painter), {minimum: 1, maximum: 8});
  assert.deepEqual(limits(steps, null), {minimum: 1, maximum: undefined});
  // A CFG below 1 is never offered, on either node.
  for (const [type, name] of [
    ['sd.sampler', 'cfg'],
    ['model.generate_image', 'cfg_scale'],
  ]) {
    const cfg = SERVED.get(type)!.inputs!.find(i => i.name === name)!;
    assert.deepEqual(limits(cfg, painter), {minimum: 1, maximum: 4});
  }
  const width = {
    name: 'width',
    label: 'Width',
    field: {kind: 'number' as const, minimum: 16, maximum: 4096},
  };
  assert.deepEqual(limits(width, painter), {minimum: 16, maximum: 4096});
});

void test('Generate image becomes the classic nodes that draw it', () => {
  const doc: WorkflowIn = {
    name: 'Test',
    nodes: {
      idea: {type: 'lab.text', inputs: {text: 'a fox'}},
      draw: {
        type: 'model.generate_image',
        inputs: {
          prompt: {from: 'idea', output: 'text'},
          negative_prompt: 'blur',
          width: 768,
          seed: 7,
          steps: 4,
          cfg_scale: 5,
          sampler: 'euler',
        },
        ui: {x: 100, y: 50},
      },
      keep: {
        type: 'lab.save_image',
        inputs: {images: {from: 'draw', output: 'image'}},
        ui: {x: 440, y: 50},
      },
    },
  };

  const next = toClassic(doc, 'draw', TYPES);

  const nodes = next.nodes!;
  assert.deepEqual(Object.keys(nodes).sort(), [
    'draw',
    'draw_checkpoint',
    'draw_latent',
    'draw_negative',
    'draw_positive',
    'draw_sampler',
    'idea',
    'keep',
  ]);
  assert.equal(nodes.draw.type, 'sd.vae_decode');
  assert.deepEqual(nodes.draw.inputs, {
    samples: {from: 'draw_sampler', output: 'latent'},
    vae: {from: 'draw_checkpoint', output: 'vae'},
  });
  assert.deepEqual(nodes.draw_positive.inputs, {
    clip: {from: 'draw_checkpoint', output: 'clip'},
    text: {from: 'idea', output: 'text'},
  });
  assert.equal(nodes.draw_negative.inputs?.text, 'blur');
  assert.deepEqual(nodes.draw_latent.inputs, {width: 768});
  assert.deepEqual(nodes.draw_sampler.inputs, {
    model: {from: 'draw_checkpoint', output: 'model'},
    positive: {from: 'draw_positive', output: 'conditioning'},
    negative: {from: 'draw_negative', output: 'conditioning'},
    latent_image: {from: 'draw_latent', output: 'latent'},
    seed: 7,
    steps: 4,
    cfg: 5,
    sampler_name: 'euler',
  });
  // What took the picture still does, moved right of the new nodes, as
  // ComfyUI's Save Image, so the graph reads as ComfyUI.
  assert.deepEqual(nodes.keep.inputs, doc.nodes!.keep.inputs);
  assert.equal(nodes.keep.type, 'comfy.save_image');
  assert.equal(nodes.idea.type, 'lab.text');
  assert.ok(nodes.keep.ui!.x! > nodes.draw.ui!.x!);
  assert.deepEqual(nodes.draw_checkpoint.ui, {x: 100, y: 50});
});

void test('a Preview the conversion fed becomes Preview Image', () => {
  const doc: WorkflowIn = {
    name: 'Test',
    nodes: {
      draw: {type: 'model.generate_image', inputs: {prompt: 'a fox'}},
      shown: {
        type: 'lab.preview_image',
        inputs: {images: {from: 'draw', output: 'image'}},
      },
    },
  };

  const nodes = toClassic(doc, 'draw', SERVED).nodes!;

  assert.equal(nodes.shown.type, 'comfy.preview_image');
  assert.equal(nodes.shown.version, SERVED.get('comfy.preview_image')!.version);
  assert.deepEqual(nodes.shown.inputs, doc.nodes!.shown.inputs);
});

void test('guidance converts to a Flux Guidance on each prompt', () => {
  const doc: WorkflowIn = {
    name: 'Test',
    nodes: {
      draw: {
        type: 'model.generate_image',
        inputs: {prompt: 'a fox', guidance: 3.5},
        ui: {x: 0, y: 0},
      },
    },
  };
  assert.equal(unconvertible(doc, 'draw'), null);

  const nodes = toClassic(doc, 'draw', SERVED).nodes!;

  assert.deepEqual(nodes.draw_guidance.inputs, {
    conditioning: {from: 'draw_positive', output: 'conditioning'},
    guidance: 3.5,
  });
  assert.deepEqual(nodes.draw_negative_guidance.inputs, {
    conditioning: {from: 'draw_negative', output: 'conditioning'},
    guidance: 3.5,
  });
  assert.deepEqual(nodes.draw_sampler.inputs?.positive, {
    from: 'draw_guidance',
    output: 'conditioning',
  });
  assert.deepEqual(nodes.draw_sampler.inputs?.negative, {
    from: 'draw_negative_guidance',
    output: 'conditioning',
  });
  // A column wider than without guidance.
  assert.ok(nodes.draw.ui!.x! > nodes.draw_sampler.ui!.x!);
  assert.ok(nodes.draw_sampler.ui!.x! > nodes.draw_guidance.ui!.x!);
});

void test('a prompt is named for the side of the KSampler it feeds', () => {
  const doc = toClassic(
    {name: 'Test', nodes: {draw: {type: 'model.generate_image'}}},
    'draw',
    TYPES,
  );
  assert.equal(role(doc, 'draw_positive'), 'positive');
  assert.equal(role(doc, 'draw_negative'), 'negative');
  assert.equal(role(doc, 'draw_sampler'), null);
  const both = connect(doc, {
    from: 'draw_positive',
    output: 'conditioning',
    to: 'draw_sampler',
    input: 'negative',
  });
  assert.equal(role(both, 'draw_positive'), null);
});

void test('a Picture that only becomes a mask is named Mask', () => {
  const painted = {from: 'painted', output: 'image'};
  const doc: WorkflowIn = {
    name: 'Test',
    nodes: {
      photo: {type: 'lab.picture'},
      painted: {type: 'lab.picture'},
      mask: {type: 'lab.image_to_mask', inputs: {image: painted}},
    },
  };
  assert.equal(role(doc, 'painted'), 'mask');
  assert.equal(role(doc, 'photo'), null);
  const shown = {
    ...doc,
    nodes: {
      ...doc.nodes,
      shown: {type: 'lab.preview_image', inputs: {images: painted}},
    },
  };
  assert.equal(role(shown, 'painted'), null);
  // ComfyUI's Load Image into Convert Image to Mask alike.
  const comfy: WorkflowIn = {
    name: 'Test',
    nodes: {
      painted: {type: 'comfy.load_image'},
      mask: {type: 'comfy.image_to_mask', inputs: {image: painted}},
    },
  };
  assert.equal(role(comfy, 'painted'), 'mask');
});

void test('what classic nodes cannot say is not converted', () => {
  const started = setInput(DOC, 'draw', 'init_image', {
    from: 'idea',
    output: 'text',
  });
  assert.match(unconvertible(started, 'draw') ?? '', /starting picture/);
  assert.equal(toClassic(started, 'draw', TYPES), started);
  const seeded = connect(DOC, {
    from: 'draw',
    output: 'seed',
    to: 'again',
    input: 'prompt',
  });
  assert.match(unconvertible(seeded, 'draw') ?? '', /seed/);
  assert.equal(unconvertible(DOC, 'ask'), 'Only Generate image.');
  assert.equal(unconvertible(DOC, 'draw'), null);
});

void test('converted ids never collide and stay short', () => {
  const long = 'd'.repeat(40);
  const doc: WorkflowIn = {
    name: 'Test',
    nodes: {
      [long]: {type: 'model.generate_image', inputs: {prompt: 'x'}},
      [`${long.slice(0, 29)}_checkpoint`]: {type: 'lab.text'},
    },
  };
  const ids = Object.keys(toClassic(doc, long, TYPES).nodes!);
  assert.equal(ids.length, 7);
  assert.ok(ids.includes(`${long.slice(0, 27)}_checkpoint_2`));
  assert.ok(ids.every(id => id.length <= 40));
  assert.equal(new Set(ids).size, ids.length);
});

void test('a conversion says every setting, on inputs its nodes have', () => {
  const draw = SERVED.get('model.generate_image')!;
  // A value for every setting a conversion can say; the rest block it.
  const settings: Record<string, string | number> = {};
  for (const [at, input] of (draw.inputs ?? []).entries()) {
    // Each its own, so one carried over cannot stand for another.
    const value =
      input.field?.kind === 'number' ? 2 + at : `${input.name} given`;
    const alone: WorkflowIn = {
      name: 'Test',
      nodes: {
        draw: {type: 'model.generate_image', inputs: {[input.name]: value}},
      },
    };
    if (input.field && !unconvertible(alone, 'draw')) {
      settings[input.name] = value;
    }
  }

  const doc = toClassic(
    {
      name: 'Test',
      nodes: {draw: {type: 'model.generate_image', inputs: settings}},
    },
    'draw',
    SERVED,
  );

  const given: unknown[] = [];
  for (const node of Object.values(doc.nodes ?? {})) {
    const type = SERVED.get(node.type);
    assert.ok(type, `the Lab has no ${node.type}`);
    for (const [name, value] of Object.entries(node.inputs ?? {})) {
      assert.ok(
        type.inputs?.some(input => input.name === name),
        `${node.type} has no input ${name}`,
      );
      given.push(value);
    }
  }
  for (const [name, value] of Object.entries(settings)) {
    assert.ok(given.includes(value), `${name} was not carried over`);
  }
  assert.ok(Object.keys(settings).length >= 8, 'too few settings convert');
});

void test('the docs’ socket colours are the legend’s, row for row', () => {
  // The reference page people read, kept from drifting from the canvas.
  const docs = readFileSync(
    new URL(
      '../../../../apps/docs/content/docs/reference/lab-workflows.mdx',
      import.meta.url,
    ),
    'utf8',
  );
  const table = docs.slice(docs.indexOf('| Socket | Colour | Shape |'));
  const rows = [...table.matchAll(/^\| `([a-z]+)`/gm)].map(match => match[1]);
  const legend = Object.keys(LEGEND);
  assert.deepEqual(rows.slice(0, legend.length), legend);
});

void test('Load LoRAs chain between a checkpoint and what takes it', () => {
  let doc: WorkflowIn = {name: 'Test', nodes: {}};
  const add = (type: string) => {
    const [next, id] = addNode(doc, SERVED.get(type)!, {x: 0, y: 0});
    doc = next;
    return id;
  };
  const ckpt = add('sd.load_checkpoint');
  const style = add('sd.load_lora');
  const detail = add('sd.load_lora_model_only');
  const sampler = add('sd.sampler');
  const encode = add('sd.encode_prompt');
  const wire = (from: string, output: string, to: string, input: string) => {
    const made = {from, output, to, input};
    assert.equal(refusal(doc, SERVED, made), null, `${to}.${input}`);
    doc = connect(doc, made);
  };

  wire(ckpt, 'model', style, 'model');
  wire(ckpt, 'clip', style, 'clip');
  wire(style, 'model', detail, 'model');
  wire(detail, 'model', sampler, 'model');
  wire(style, 'clip', encode, 'clip');

  assert.equal(
    refusal(doc, SERVED, {
      from: style,
      output: 'clip',
      to: detail,
      input: 'model',
    }),
    'Model takes a model, not a CLIP.',
  );
  assert.deepEqual(
    order(doc).filter(id => [ckpt, style, detail, sampler].includes(id)),
    [ckpt, style, detail, sampler],
  );
});

const PAPER_CUT = {
  id: 'paper-cut',
  name: 'Paper Cut',
  trained_words: ['papercut'],
  covers: ['model'],
};
const SDXL: Loras = {
  family: 'sdxl',
  family_name: 'SDXL',
  supported: true,
  why_not: null,
  loras: [PAPER_CUT],
};

void test('a LoRA is offered by the library, and one it lost is missing', () => {
  assert.deepEqual(loraOffer(SDXL, 'paper-cut'), {
    kind: 'offered',
    loras: [PAPER_CUT],
    chosen: PAPER_CUT,
    missing: null,
  });
  assert.deepEqual(loraOffer(SDXL, undefined), {
    kind: 'offered',
    loras: [PAPER_CUT],
    chosen: null,
    missing: null,
  });
  assert.deepEqual(loraOffer({...SDXL, loras: []}, 'paper-cut'), {
    kind: 'offered',
    loras: [],
    chosen: null,
    missing: 'paper-cut',
  });
});

void test('a model that takes no LoRAs says why', () => {
  const sd3: Loras = {
    family: 'sd3',
    family_name: 'Stable Diffusion 3',
    supported: false,
    why_not: 'Bloom cannot check SD3 LoRAs yet.',
    loras: [],
  };

  assert.deepEqual(loraOffer(sd3, 'paper-cut'), {
    kind: 'unsupported',
    why: 'Bloom cannot check SD3 LoRAs yet.',
  });
});

void test('a node’s pictures fold away, and stay so as it moves', () => {
  const doc: WorkflowIn = {
    name: 'W',
    nodes: {draw: {type: 'model.generate_image', ui: {x: 0, y: 0}}},
  };

  const hidden = setPicturesHidden(doc, 'draw', true);
  const moved = move(hidden, [['draw', {x: 10.4, y: 20}]]);
  const [copied, copy] = duplicate(moved, 'draw');
  const shown = setPicturesHidden(moved, 'draw', false);

  assert.deepEqual(moved.nodes?.draw.ui, {x: 10, y: 20, pictures_hidden: true});
  assert.equal(copied.nodes?.[copy].ui?.pictures_hidden, true);
  // Left out when shown, as the module saves it.
  assert.deepEqual(shown.nodes?.draw.ui, {x: 10, y: 20});
});

void test('a sampler’s picture has the proportions of its latent', () => {
  const link = (from: string, output = 'latent') => ({from, output});
  const doc: WorkflowIn = {
    name: 'W',
    nodes: {
      latent: {type: 'sd.empty_latent', inputs: {width: 768, height: 512}},
      first: {type: 'sd.sampler', inputs: {latent_image: link('latent')}},
      upscale: {type: 'sd.latent_upscale_by', inputs: {samples: link('first')}},
      second: {type: 'sd.sampler', inputs: {latent_image: link('upscale')}},
      photo: {type: 'lab.picture'},
      encode: {type: 'sd.vae_encode', inputs: {pixels: link('photo', 'image')}},
      repaint: {type: 'sd.sampler', inputs: {latent_image: link('encode')}},
      draw: {type: 'model.generate_image', inputs: {height: 640}},
      plain: {type: 'sd.sampler'},
    },
  };
  const made = () => ({
    type: 'image' as const,
    id: 'p',
    width: 300,
    height: 600,
  });
  const aspect = (id: string) => drawnAspect(doc, id, SERVED, made);

  assert.equal(aspect('first'), 768 / 512);
  assert.equal(aspect('second'), 768 / 512);
  assert.equal(aspect('repaint'), 0.5);
  // One side alone makes a square.
  assert.equal(aspect('draw'), 1);
  assert.equal(aspect('plain'), 1);
});

void test('a Reroute passes on the type of what is wired in', () => {
  const doc: WorkflowIn = {
    name: 'Rerouted',
    nodes: {
      picture: {type: 'lab.invert', inputs: {}},
      on: {type: 'comfy.reroute', inputs: {}},
      again: {
        type: 'comfy.reroute',
        inputs: {input: {from: 'on', output: 'output'}},
      },
      flip: {type: 'comfy.image_invert', inputs: {}},
      words: {type: 'lab.text', inputs: {text: 'a fox'}},
    },
  };
  const out = {from: 'again', output: 'output'};
  assert.equal(outputType(doc, SERVED, out), 'any');
  assert.equal(source(doc, SERVED, out), null);
  const fed = setInput(doc, 'on', 'input', {from: 'picture', output: 'image'});
  assert.equal(outputType(fed, SERVED, out), 'image');
  assert.deepEqual(source(fed, SERVED, out), {
    from: 'picture',
    output: 'image',
  });
  // What it carries meets what it feeds as a wire from the source would.
  const wire = {from: 'again', output: 'output', to: 'flip', input: 'image'};
  assert.equal(refusal(fed, SERVED, wire), null);
  const said = setInput(doc, 'on', 'input', {from: 'words', output: 'text'});
  assert.equal(refusal(said, SERVED, wire), 'Image takes a picture, not text.');
});

void test('a Reroute takes nothing that what it feeds would refuse', () => {
  const doc: WorkflowIn = {
    name: 'Rerouted',
    nodes: {
      words: {type: 'lab.text', inputs: {text: 'a fox'}},
      picture: {type: 'lab.invert', inputs: {}},
      on: {type: 'comfy.reroute', inputs: {}},
      flip: {
        type: 'comfy.image_invert',
        inputs: {image: {from: 'on', output: 'output'}},
      },
    },
  };
  const words = {from: 'words', output: 'text', to: 'on', input: 'input'};
  assert.equal(
    refusal(doc, SERVED, words),
    'What it feeds takes a picture, not text.',
  );
  const picture = {from: 'picture', output: 'image', to: 'on', input: 'input'};
  assert.equal(refusal(doc, SERVED, picture), null);
  const loop = {from: 'flip', output: 'image', to: 'on', input: 'input'};
  assert.equal(refusal(doc, SERVED, loop), 'That would make a loop.');
});
