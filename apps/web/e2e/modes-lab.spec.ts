import {Buffer} from 'node:buffer';
import {crc32, deflateSync} from 'node:zlib';

import {request} from '@playwright/test';
import type {APIRequestContext, FrameLocator, Page} from '@playwright/test';

import {ADMIN, expect, test} from './fixtures.ts';

// Needs the stand-in model manager (e2e/models.py): its chat model answers
// "Sure, here you are." and its image model draws a gradient.

async function openLab(page: Page): Promise<FrameLocator> {
  const enabled = await page.request.post('/api/v1/modules/lab/enable', {
    timeout: 120_000,
  });
  expect(enabled.ok()).toBe(true);
  // Each test starts from no workflows: the empty page offers starters.
  const listed = await page.request.get('/api/modules/lab/workflows');
  for (const {id} of (await listed.json()) as {id: string}[]) {
    await page.request.delete(`/api/modules/lab/workflows/${id}`);
  }
  await page.goto('/m/lab');
  return page.frameLocator('iframe[title="Module"]');
}

test('the Lab is in Advanced only', async ({page, mode}) => {
  const lab = await openLab(page);
  const shown = mode === 'advanced' ? 1 : 0;

  await expect(page.getByRole('heading', {level: 1}).first()).toBeVisible();
  await expect(
    page.getByRole('navigation').getByRole('link', {name: 'Lab'}),
  ).toHaveCount(shown);
  if (mode === 'simple') {
    // The link someone shared says where the page went, and nothing loads.
    await expect(page.getByText('This is part of Advanced')).toBeVisible();
    await expect(page.locator('iframe[title="Module"]')).toHaveCount(0);
    return;
  }
  await expect(lab.getByRole('heading', {name: 'Lab'})).toBeVisible();
  await expect(
    lab.getByRole('button', {name: /Chat writes the prompt/}),
  ).toBeVisible();
});

test('a starter runs, and shows what it made after a reload', async ({
  page,
  mode,
}) => {
  test.skip(mode === 'simple', 'The Lab is absent from Simple (above).');
  let lab = await openLab(page);

  await lab.getByRole('button', {name: /Chat writes the prompt/}).click();
  await expect(lab.getByRole('textbox', {name: 'Workflow name'})).toHaveValue(
    'Chat writes the prompt',
  );
  await lab.getByRole('button', {name: 'Run', exact: true}).click();

  const writer = lab.getByRole('group', {name: 'Chat “writer”'});
  await expect(writer.getByText('Sure, here you are.')).toBeVisible();
  const picture = lab.getByRole('button', {
    name: /^Open the picture of “draw”/,
  });
  await expect(picture).toBeVisible({timeout: 30_000});
  await expect(
    lab.getByRole('button', {name: 'Run', exact: true}),
  ).toBeVisible();

  // Opened again, the canvas reads the run's log and shows the same.
  await page.reload();
  lab = page.frameLocator('iframe[title="Module"]');
  await expect(
    lab.getByRole('button', {name: /^Open the picture of “draw”/}),
  ).toBeVisible();
  await picture.click();
  await expect(lab.getByRole('dialog').getByRole('img')).toBeVisible();
  await page.keyboard.press('Escape');

  // The breadcrumb leads back; the saved picture is in the gallery.
  await page
    .getByRole('navigation', {name: 'Breadcrumb'})
    .getByRole('link', {name: 'Lab'})
    .click();
  await expect(lab.getByRole('button', {name: 'Open picture 1'})).toBeVisible();
});

test('a phone lists the steps, with the graph a tap away', async ({
  page,
  mode,
}) => {
  test.skip(mode === 'simple', 'The Lab is absent from Simple (above).');
  await page.setViewportSize({width: 390, height: 844});
  const lab = await openLab(page);
  await lab.getByRole('button', {name: /Chat writes the prompt/}).click();

  const steps = lab.getByRole('list', {
    name: 'Steps, in the order a run takes them',
  });
  await expect(steps.getByRole('listitem')).toHaveCount(4);
  await expect(steps.getByRole('listitem').first()).toHaveAttribute(
    'data-step',
    'idea',
  );
  await expect(lab.getByRole('group', {name: 'Zoom'})).toHaveCount(0);

  await lab.getByRole('button', {name: 'Run', exact: true}).click();
  await expect(
    steps.getByRole('button', {name: /^Open the picture of “draw”/}),
  ).toBeVisible({timeout: 30_000});

  await lab.getByRole('radio', {name: 'Graph'}).click();
  await expect(steps).toHaveCount(0);
  await expect(lab.getByRole('group', {name: 'Zoom'})).toBeVisible();
  await expect(lab.getByRole('group', {name: 'Chat “writer”'})).toBeVisible();
});

test('nodes are added, wired and undone from the keyboard', async ({
  page,
  mode,
}) => {
  test.skip(mode === 'simple', 'The Lab is absent from Simple (above).');
  const lab = await openLab(page);
  await lab.getByRole('button', {name: 'New workflow'}).click();
  await expect(lab.getByText('Nothing here yet')).toBeVisible();

  const add = lab.getByRole('button', {name: 'Add a node'});
  for (const name of ['Text', 'Chat']) {
    await add.click();
    await lab.getByRole('combobox', {name: 'Find a node'}).fill(name);
    await page.keyboard.press('Enter');
  }
  const text = lab.getByRole('group', {name: 'Text “text”'});
  const chat = lab.getByRole('group', {name: 'Chat “chat”'});
  await expect(chat).toBeVisible();
  await text.getByRole('textbox', {name: 'Text'}).fill('a heron');

  // Only outputs that fit, and never one that would make a loop.
  await chat.getByRole('button', {name: 'Connect Prompt'}).click();
  const menu = lab.getByRole('menu');
  await expect(menu.getByRole('menuitem')).toHaveCount(1);
  await menu.getByRole('menuitem', {name: /Text · Text/}).click();
  const disconnect = chat.getByRole('button', {name: 'Disconnect Prompt'});
  await expect(disconnect).toBeAttached();
  // The wire and its sockets carry the type they connect, as colour does.
  await expect(
    lab.locator('.react-flow__edge[data-socket="text"]'),
  ).toHaveCount(1);
  await expect(chat.getByLabel('Prompt in', {exact: true})).toHaveAttribute(
    'data-socket',
    'text',
  );

  await disconnect.focus();
  await page.keyboard.press('Enter');
  await expect(disconnect).toHaveCount(0);
  await lab.getByRole('button', {name: 'Undo'}).click();
  await expect(disconnect).toBeAttached();
  await lab.getByRole('button', {name: 'Redo'}).click();
  await expect(disconnect).toHaveCount(0);

  // A run says what is missing, on the node.
  await lab.getByRole('button', {name: 'Run', exact: true}).click();
  await expect(
    chat.getByText('“Chat” needs its prompt', {exact: false}),
  ).toBeVisible();
});

test('the menu of nodes keeps Simple and Advanced apart', async ({
  page,
  mode,
}) => {
  test.skip(mode === 'simple', 'The Lab is absent from Simple (above).');
  const lab = await openLab(page);
  await lab.getByRole('button', {name: 'New workflow'}).click();
  await expect(lab.getByText('Nothing here yet')).toBeVisible();

  const addButton = lab.getByRole('button', {name: 'Add a node'});
  await addButton.click();
  const menu = lab.getByRole('dialog', {name: 'Add a node'});
  const find = menu.getByRole('combobox', {name: 'Find a node'});
  await expect(find).toBeFocused();
  const simple = menu.getByRole('listbox', {name: 'Simple nodes'});
  await expect(simple.getByRole('option', {name: 'Chat'})).toBeVisible();
  await expect(simple.getByRole('option', {name: 'KSampler'})).toHaveCount(0);
  // Tab moves on to the switch, as in any dialog; its arrows choose.
  await page.keyboard.press('Tab');
  await expect(menu.getByRole('radio', {name: 'Simple'})).toBeFocused();
  await page.keyboard.press('ArrowRight');
  const advanced = menu.getByRole('listbox', {name: 'Advanced nodes'});
  await expect(advanced.getByRole('option', {name: 'KSampler'})).toBeVisible();
  await expect(advanced.getByRole('option', {name: 'Chat'})).toHaveCount(0);

  // A ComfyUI name under Simple says where its node is.
  await menu.getByRole('radio', {name: 'Simple'}).click();
  await find.fill('KSampler');
  await expect(menu.getByText('No simple node does that.')).toBeVisible();
  await menu.getByRole('button', {name: /^\d+ more in Advanced$/}).click();
  await expect(
    advanced.getByRole('option', {name: 'KSampler', selected: true}),
  ).toBeVisible();
  // Beside the list, what the highlighted node does and is in ComfyUI.
  await expect(menu.getByRole('heading', {name: 'KSampler'})).toBeVisible();
  await expect(menu.getByText('ComfyUI: KSampler')).toBeVisible();
  await expect(find).toBeFocused();

  // The arrows move the highlight, round the ends; Enter adds it.
  await menu.getByRole('radio', {name: 'Simple'}).click();
  await find.fill('');
  await expect(simple.getByRole('option', {selected: true})).toHaveText('Chat');
  await page.keyboard.press('ArrowUp');
  await expect(simple.getByRole('option', {selected: true})).toHaveText(
    'Picture from mask',
  );
  await page.keyboard.press('ArrowDown');
  await page.keyboard.press('ArrowDown');
  await expect(simple.getByRole('option', {selected: true})).toHaveText(
    'Generate image',
  );
  await page.keyboard.press('Enter');
  await expect(menu).toHaveCount(0);
  await expect(
    lab.getByRole('group', {name: 'Generate image “generate_image”'}),
  ).toBeVisible();

  // It opens again with an empty search.
  await addButton.click();
  await expect(find).toHaveValue('');
  await page.keyboard.press('Escape');
  await expect(menu).toHaveCount(0);

  // Right-click on the canvas opens it too, and the node goes there.
  const pane = lab.locator('.react-flow__pane');
  const box = await pane.boundingBox();
  const near = async (id: string, at: {x: number; y: number}) => {
    const placed = await lab
      .locator(`.react-flow__node[data-id="${id}"]`)
      .boundingBox();
    expect(Math.abs((placed?.x ?? 0) - ((box?.x ?? 0) + at.x))).toBeLessThan(2);
    expect(Math.abs((placed?.y ?? 0) - ((box?.y ?? 0) + at.y))).toBeLessThan(2);
  };
  const corner = {x: 40, y: 40};
  await pane.click({button: 'right', position: corner});
  await expect(menu).toBeVisible();
  await find.fill('Text');
  await page.keyboard.press('Enter');
  await near('text', corner);

  // Inside a node, a right-click or a double-click is the field's own.
  const field = lab
    .getByRole('group', {name: 'Text “text”'})
    .getByRole('textbox', {name: 'Text'});
  await field.click({button: 'right'});
  await field.dblclick();
  await expect(menu).toHaveCount(0);

  // A double-click on the canvas opens it, as in ComfyUI, low or not.
  const low = {
    x: Math.round((box?.width ?? 800) - 340),
    y: Math.round((box?.height ?? 600) - 200),
  };
  await pane.dblclick({position: low});
  await expect(menu).toBeVisible();
  await find.fill('Number');
  await page.keyboard.press('Enter');
  await near('number', low);

  // Escape closes it.
  await pane.dblclick({position: {x: low.x, y: corner.y}});
  await expect(menu).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(menu).toHaveCount(0);
});

test("each simple picture node has ComfyUI's twin in Advanced", async ({
  page,
  mode,
}) => {
  test.skip(mode === 'simple', 'The Lab is absent from Simple (above).');
  const lab = await openLab(page);
  await lab.getByRole('button', {name: 'New workflow'}).click();
  await lab.getByRole('button', {name: 'Add a node'}).click();
  const menu = lab.getByRole('dialog', {name: 'Add a node'});
  const find = menu.getByRole('combobox', {name: 'Find a node'});
  const simple = menu.getByRole('listbox', {name: 'Simple nodes'});
  const advanced = menu.getByRole('listbox', {name: 'Advanced nodes'});

  // Picture is Simple's alone, Load Image Advanced's.
  await menu.getByRole('radio', {name: 'Simple'}).click();
  await expect(
    simple.getByRole('option', {name: 'Picture', exact: true}),
  ).toBeVisible();
  await expect(simple.getByRole('option', {name: 'Load Image'})).toHaveCount(0);
  // ComfyUI's name in Simple finds nothing there, and says where it is.
  await find.fill('LoadImage');
  await expect(menu.getByText('No simple node does that.')).toBeVisible();
  await menu.getByRole('button', {name: '1 more in Advanced'}).click();
  await expect(
    advanced.getByRole('option', {name: 'Load Image', selected: true}),
  ).toBeVisible();
  await find.fill('');
  await expect(
    advanced.getByRole('option', {name: 'Picture', exact: true}),
  ).toHaveCount(0);
  for (const section of ['Image', 'Mask', 'Utilities']) {
    await expect(
      advanced.getByRole('group', {name: section, exact: true}),
    ).toBeAttached();
  }

  // Added, it keeps the name it was added under.
  await find.fill('Load Image');
  await page.keyboard.press('Enter');
  await expect(menu).toHaveCount(0);
  await expect(
    lab.getByRole('group', {name: 'Load Image “load_image”'}),
  ).toBeVisible();
});

test("a node pack's node is found by its class name and added", async ({
  page,
  mode,
}) => {
  test.skip(mode === 'simple', 'The Lab is absent from Simple (above).');
  const lab = await openLab(page);
  await lab.getByRole('button', {name: 'New workflow'}).click();
  await lab.getByRole('button', {name: 'Add a node'}).click();
  const menu = lab.getByRole('dialog', {name: 'Add a node'});
  const find = menu.getByRole('combobox', {name: 'Find a node'});
  const advanced = menu.getByRole('listbox', {name: 'Advanced nodes'});

  await menu.getByRole('radio', {name: 'Advanced'}).click();
  for (const section of [
    'Custom Scripts',
    'Essentials',
    'KJNodes',
    'WAS Suite',
  ]) {
    await expect(
      advanced.getByRole('group', {name: section, exact: true}),
    ).toBeAttached();
  }
  await find.fill('ImageResize+');
  await expect(
    advanced.getByRole('option', {name: 'Image Resize', selected: true}),
  ).toBeVisible();
  // The pane beside it says which pack it comes from.
  await expect(
    menu.getByText('ComfyUI_essentials: ImageResize+'),
  ).toBeVisible();
  await page.keyboard.press('Enter');
  await expect(menu).toHaveCount(0);
  await expect(
    lab.getByRole('group', {name: 'Image Resize “image_resize”'}),
  ).toBeVisible();
});

test('a node starter reads as ComfyUI throughout', async ({page, mode}) => {
  test.skip(mode === 'simple', 'The Lab is absent from Simple (above).');
  const lab = await openLab(page);
  await lab.getByRole('button', {name: /Inpaint \(nodes\)/}).click();
  for (const name of [
    'Load Checkpoint “checkpoint”',
    'Load Image “photo”',
    'Load Image “painted”',
    'Convert Image to Mask “mask”',
    'KSampler “sampler”',
    'Save Image “keep”',
  ]) {
    await expect(lab.getByRole('group', {name})).toBeVisible();
  }
  for (const simple of ['Picture', 'Mask from picture', 'Save to gallery']) {
    await expect(
      lab.getByRole('group', {name: new RegExp(`^${simple} “`)}),
    ).toHaveCount(0);
  }
});

/** A PNG of `width` by `height` whose pixels `colour` gives, as RGB. */
function png(
  width: number,
  height: number,
  colour: (x: number, y: number) => [number, number, number],
): Buffer {
  const rows = Buffer.alloc((width * 3 + 1) * height);
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      rows.set(colour(x, y), y * (width * 3 + 1) + 1 + x * 3);
    }
  }
  const chunk = (kind: string, data: Buffer) => {
    const body = Buffer.concat([Buffer.from(kind), data]);
    const sizes = Buffer.alloc(8);
    sizes.writeUInt32BE(data.length, 0);
    sizes.writeUInt32BE(crc32(body), 4);
    return Buffer.concat([sizes.subarray(0, 4), body, sizes.subarray(4)]);
  };
  const header = Buffer.alloc(13);
  header.writeUInt32BE(width, 0);
  header.writeUInt32BE(height, 4);
  header.set([8, 2, 0, 0, 0], 8);
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk('IHDR', header),
    chunk('IDAT', deflateSync(rows)),
    chunk('IEND', Buffer.alloc(0)),
  ]);
}

/**
 * The Inpaint (nodes) starter with its two pictures uploaded, saved and
 * open: a soft photo, and a white disc on black where to repaint. Its
 * prompt has the stand-in take a second a step.
 */
async function openInpaint(page: Page): Promise<FrameLocator> {
  await openLab(page);
  const upload = async (picture: Buffer) => {
    const sent = await page.request.post('/api/modules/lab/pictures', {
      data: {data: picture.toString('base64')},
    });
    expect(sent.ok()).toBe(true);
    return ((await sent.json()) as {id: string}).id;
  };
  const photo = await upload(
    png(384, 256, (x, y) => [200 - y / 4, 150 + x / 8, 120 + y / 3]),
  );
  const painted = await upload(
    png(384, 256, (x, y) =>
      Math.hypot(x - 192, y - 128) < 80 ? [255, 255, 255] : [0, 0, 0],
    ),
  );
  const starters = (await (
    await page.request.get('/api/modules/lab/starters')
  ).json()) as {
    id: string;
    workflow: {nodes: Record<string, {inputs: Record<string, unknown>}>};
  }[];
  const {nodes} = starters.find(each => each.id === 'inpaint')!.workflow;
  nodes.photo.inputs.image = photo;
  nodes.painted.inputs.image = painted;
  nodes.positive.inputs.text = 'Slowly, a vase of white tulips';
  const made = await page.request.post('/api/modules/lab/workflows', {
    data: {name: 'Tulips', nodes},
  });
  expect(made.ok()).toBe(true);
  await page.reload();
  const lab = page.frameLocator('iframe[title="Module"]');
  await lab.getByRole('button', {name: /^Tulips/}).click();
  return lab;
}

test('a KSampler previews its picture as it samples, and every picture node shows its own', async ({
  page,
  mode,
}) => {
  test.skip(mode === 'simple', 'The Lab is absent from Simple (above).');
  const lab = await openInpaint(page);
  const sampler = lab.getByRole('group', {name: 'KSampler “sampler”'});
  const decode = lab.getByRole('group', {name: 'VAE Decode “decode”'});

  await lab.getByRole('button', {name: 'Run', exact: true}).click();
  // While it samples, the KSampler shows the picture coming and how far it
  // is; the VAE Decode only that it works.
  await expect(
    sampler.getByRole('img', {name: /^Preview of “sampler”, step \d of 4$/}),
  ).toBeVisible({timeout: 30_000});
  await expect(sampler.getByRole('progressbar')).toBeVisible();
  await expect(decode.getByRole('progressbar')).toHaveCount(0);
  await expect(lab.getByRole('button', {name: 'Stop'})).toBeVisible();

  // Then each node shows what it made: the mask as its black and white
  // picture. The KSampler keeps its last preview while the page is open.
  await expect(
    decode.getByRole('button', {name: /^Open the picture of “decode”, /}),
  ).toBeVisible({timeout: 30_000});
  await expect(
    lab
      .getByRole('group', {name: 'Convert Image to Mask “mask”'})
      .getByRole('button', {name: 'Open the mask of “mask”, 384 × 256'}),
  ).toBeVisible();
  await expect(
    sampler.getByRole('img', {name: 'Preview of “sampler”, step 4 of 4'}),
  ).toBeVisible();
  // A node folded into the model manager's call has no picture of its own.
  await expect(
    lab
      .getByRole('group', {name: 'VAE Encode “encode”'})
      .getByRole('region', {name: /^Results of/}),
  ).toHaveCount(0);

  // Folded away, and so it stays: it is saved with the workflow.
  const saved = page.waitForResponse(
    response =>
      response.request().method() === 'PUT' &&
      response.url().includes('/api/modules/lab/workflows/'),
  );
  await decode.getByRole('button', {name: 'Hide what “decode” made'}).click();
  await expect(
    decode.getByRole('button', {name: /^Open the picture of “decode”/}),
  ).toHaveCount(0);
  expect((await saved).ok()).toBe(true);
  // How the canvas looks is no step of undo.
  await expect(lab.getByRole('button', {name: 'Undo'})).toBeDisabled();
  await page.reload();
  const again = page.frameLocator('iframe[title="Module"]');
  const shown = again
    .getByRole('group', {name: 'VAE Decode “decode”'})
    .getByRole('button', {name: 'Show what “decode” made'});
  await expect(shown).toHaveAttribute('aria-expanded', 'false');
  // A preview is never kept: opened again, the KSampler shows none.
  await expect(
    again
      .getByRole('group', {name: 'KSampler “sampler”'})
      .getByRole('img', {name: /^Preview of/}),
  ).toHaveCount(0);
  await shown.click();
  await expect(
    again.getByRole('button', {name: /^Open the picture of “decode”/}),
  ).toBeVisible();
});

// Past the 10,000 characters a run sends of a text.
const STORY = 'fox '.repeat(2_500) + 'the end';

test('nodes show the numbers and text they made, and two pictures compared', async ({
  page,
  mode,
}) => {
  test.skip(mode === 'simple', 'The Lab is absent from Simple (above).');
  await openLab(page);
  const upload = async (picture: Buffer) => {
    const sent = await page.request.post('/api/modules/lab/pictures', {
      data: {data: picture.toString('base64')},
    });
    expect(sent.ok()).toBe(true);
    return ((await sent.json()) as {id: string}).id;
  };
  const dark = await upload(png(64, 48, () => [40, 40, 40]));
  const light = await upload(png(64, 48, () => [220, 220, 220]));
  const at = (x: number, y: number) => ({x: x * 360, y: y * 260});
  const nodes = {
    sum: {
      type: 'comfy.custom_scripts.math_expression',
      inputs: {expression: '1 + 2 / 4'},
      ui: at(0, 0),
    },
    on: {
      type: 'comfy.reroute',
      inputs: {input: {from: 'sum', output: 'float'}},
      ui: at(1, 0),
    },
    shown: {
      type: 'comfy.rgthree.display_any',
      inputs: {source: {from: 'on', output: 'output'}},
      ui: at(1.5, 0),
    },
    words: {
      type: 'lab.text',
      inputs: {text: 'A fox in the snow'},
      ui: at(0, 1),
    },
    show: {
      type: 'comfy.custom_scripts.show_text',
      inputs: {text: {from: 'words', output: 'text'}},
      ui: at(1, 1),
    },
    story: {type: 'lab.text', inputs: {text: STORY}, ui: at(0, 4)},
    long: {
      type: 'comfy.custom_scripts.show_text',
      inputs: {text: {from: 'story', output: 'text'}},
      ui: at(1, 4),
    },
    a: {type: 'comfy.load_image', inputs: {image: dark}, ui: at(0, 2)},
    b: {type: 'comfy.load_image', inputs: {image: light}, ui: at(0, 3)},
    compare: {
      type: 'comfy.rgthree.image_comparer',
      inputs: {
        image_a: {from: 'a', output: 'image'},
        image_b: {from: 'b', output: 'image'},
      },
      ui: at(1, 2),
    },
  };
  const made = await page.request.post('/api/modules/lab/workflows', {
    data: {name: 'Shown', nodes},
  });
  expect(made.ok()).toBe(true);
  await page.reload();
  const lab = page.frameLocator('iframe[title="Module"]');
  await lab.getByRole('button', {name: /^Shown/}).click();
  await lab.getByRole('button', {name: 'Run', exact: true}).click();

  // Each number on a line of its own, under the node that made it.
  const sums = lab
    .getByRole('group', {name: 'Math Expression “sum”'})
    .getByRole('group', {name: 'Text and numbers of “sum”'});
  await expect(sums).toContainText('Int1', {timeout: 30_000});
  await expect(sums).toContainText('Float1.5');
  // Through the Reroute, which is no step of the run, to Display Any.
  await expect(
    lab
      .getByRole('group', {name: 'Display Any “shown”'})
      .getByRole('region', {name: 'Results of “shown”'}),
  ).toContainText('1.5');
  await expect(
    lab.getByRole('group', {name: 'Reroute “on”'}).getByRole('region'),
  ).toHaveCount(0);
  // Show Text shows what it is given, and a Text node does not echo its own.
  await expect(
    lab
      .getByRole('group', {name: 'Show Text “show”'})
      .getByRole('region', {name: 'Results of “show”'}),
  ).toContainText('A fox in the snow');
  await expect(
    lab
      .getByRole('group', {name: 'Text “words”'})
      .getByRole('region', {name: /^Results of/}),
  ).toHaveCount(0);

  // A text past what the run sends shows its start, and all of it on
  // request; a copy is always of all of it.
  const long = lab.getByRole('group', {name: 'Show Text “long”'});
  await expect(long).toContainText(
    `The first 10,000 of ${STORY.length.toLocaleString('en')} characters.`,
  );
  await expect(long).not.toContainText('the end');
  await long.getByRole('button', {name: 'Show all'}).click();
  await expect(long).toContainText('the end');
  await expect(long).not.toContainText('The first 10,000');
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write']);
  await long
    .getByRole('button', {name: 'Copy the string of “long”'})
    .click({force: true});
  await expect(
    long.getByRole('button', {name: 'Copied the string of “long”'}),
  ).toBeAttached();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(STORY);

  // The comparer's slider moves by keyboard and says where it is.
  const slider = lab.getByRole('slider', {
    name: 'Compare the pictures of “compare”',
  });
  await expect(slider).toHaveValue('50');
  await slider.focus();
  await page.keyboard.press('ArrowRight');
  await page.keyboard.press('ArrowRight');
  await expect(slider).toHaveValue('52');
  await expect(slider).toHaveAttribute(
    'aria-valuetext',
    'Image a to 52%, image b from there',
  );
  await page.keyboard.press('Home');
  await expect(slider).toHaveValue('0');
});

/** The id of the picture a node drew in its workflow's last run. */
async function drawn(page: Page, node: string): Promise<string> {
  const [{id}] = (await (
    await page.request.get('/api/modules/lab/workflows')
  ).json()) as {id: string}[];
  const found = await page.request.get(`/api/modules/lab/workflows/${id}`);
  const {last_run} = (await found.json()) as {last_run: {id: string}};
  const events = await page.request.get(
    `/api/modules/lab/runs/${last_run.id}/events`,
  );
  for (const line of (await events.text()).split('\n')) {
    if (!line.startsWith('data:')) continue;
    const {event} = JSON.parse(line.slice(5));
    if (event.node === node && event.state === 'done') {
      return event.outputs.image.id;
    }
  }
  throw new Error(`“${node}” drew nothing.`);
}

test('Generate image converts to classic nodes that draw the same', async ({
  page,
  mode,
}) => {
  const lab = await openLab(page);
  if (mode === 'simple') {
    // The classic nodes are part of the Lab, which Simple does not show.
    await expect(page.locator('iframe[title="Module"]')).toHaveCount(0);
    await expect(page.getByText('KSampler')).toHaveCount(0);
    return;
  }
  await lab.getByRole('button', {name: 'New workflow'}).click();
  const add = lab.getByRole('button', {name: 'Add a node'});
  await add.click();
  // ComfyUI's names find its nodes, among the Advanced ones.
  await lab.getByRole('combobox', {name: 'Find a node'}).fill('CLIPTextEncode');
  await lab.getByRole('button', {name: /more in Advanced$/}).click();
  await expect(
    lab.getByRole('option', {name: /^CLIP Text Encode/}),
  ).toBeVisible();
  await lab.getByRole('radio', {name: 'Simple'}).click();
  await lab.getByRole('combobox', {name: 'Find a node'}).fill('Generate image');
  await page.keyboard.press('Enter');
  const draw = lab.getByRole('group', {
    name: 'Generate image “generate_image”',
  });
  await draw.getByRole('textbox', {name: 'Prompt'}).fill('a heron at dawn');
  await draw.getByRole('button', {name: /^More settings/}).click();
  await draw.getByRole('textbox', {name: 'Seed'}).fill('7');
  // Every setting the stand-in model takes, so the conversion must carry
  // each over for the same picture to come back.
  await draw.getByRole('textbox', {name: 'Avoid'}).fill('fog');
  await draw.getByRole('spinbutton', {name: 'Width'}).fill('384');
  await draw.getByRole('spinbutton', {name: 'Height'}).fill('256');
  await draw.getByRole('spinbutton', {name: 'Steps'}).fill('6');
  await draw.getByRole('spinbutton', {name: 'CFG scale'}).fill('3');
  await draw.getByRole('combobox', {name: 'Sampler'}).click();
  await lab.getByRole('option', {name: 'heun'}).click();

  const run = lab.getByRole('button', {name: 'Run', exact: true});
  const picture = lab.getByRole('button', {
    name: /^Open the picture of “generate_image”/,
  });
  await run.click();
  await expect(picture).toBeVisible({timeout: 30_000});
  await expect(run).toBeVisible();
  const before = await drawn(page, 'generate_image');

  await draw.getByRole('button', {name: 'More for “generate_image”'}).click();
  await lab.getByRole('menuitem', {name: 'Convert to nodes'}).click();
  const decode = lab.getByRole('group', {name: 'VAE Decode “generate_image”'});
  await expect(decode).toBeVisible();
  const sampler = lab.getByRole('group', {
    name: 'KSampler “generate_image_sampler”',
  });
  await expect(sampler).toBeVisible();
  // A KSampler's settings show whole, its sockets typed; its prompts say
  // which side they feed.
  await expect(sampler.getByRole('textbox', {name: 'Seed'})).toBeVisible();
  await expect(
    sampler.getByRole('spinbutton', {name: 'Denoise'}),
  ).toBeVisible();
  await expect(
    sampler.getByRole('button', {name: /^More settings/}),
  ).toHaveCount(0);
  await expect(sampler.getByLabel('Latent in', {exact: true})).toHaveAttribute(
    'data-socket',
    'latent',
  );
  await expect(
    lab.locator('.react-flow__edge[data-socket="conditioning"]'),
  ).toHaveCount(2);
  await expect(
    lab.getByRole('group', {
      name: 'CLIP Text Encode “generate_image_negative”',
    }),
  ).toContainText('Negative');

  await run.click();
  await expect(lab.getByRole('button', {name: 'Stop'})).toBeVisible();
  await expect(run).toBeVisible({timeout: 30_000});
  await expect(
    decode.getByRole('button', {name: /^Open the picture of “generate_image”/}),
  ).toBeVisible();
  // The same seed draws the same picture, kept once by its content.
  expect(await drawn(page, 'generate_image')).toBe(before);
});

test('a refusal shows on the classic node it is about', async ({
  page,
  mode,
}) => {
  test.skip(mode === 'simple', 'The Lab is absent from Simple (above).');
  await openLab(page);
  const link = (from: string, output: string) => ({from, output});
  const encode = (text: string) => ({
    type: 'sd.encode_prompt',
    inputs: {clip: link('ckpt', 'clip'), text},
  });
  const sampler = (latent: string, output: string) => ({
    type: 'sd.sampler',
    inputs: {
      model: link('ckpt', 'model'),
      positive: link('pos', 'conditioning'),
      negative: link('neg', 'conditioning'),
      latent_image: link(latent, output),
      seed: 3,
    },
  });
  const made = await page.request.post('/api/modules/lab/workflows', {
    data: {
      name: 'Three samplers',
      nodes: {
        ckpt: {type: 'sd.load_checkpoint'},
        pos: encode('a heron'),
        neg: encode(''),
        empty: {type: 'sd.empty_latent'},
        first: sampler('empty', 'latent'),
        second: sampler('first', 'latent'),
        third: sampler('second', 'latent'),
        out: {
          type: 'sd.vae_decode',
          inputs: {samples: link('third', 'latent'), vae: link('ckpt', 'vae')},
        },
      },
    },
  });
  expect(made.ok()).toBe(true);
  await page.reload();
  const lab = page.frameLocator('iframe[title="Module"]');
  await lab.getByRole('button', {name: /^Three samplers/}).click();
  await lab.getByRole('button', {name: 'Run', exact: true}).click();

  const third = lab.getByRole('group', {name: 'KSampler “third”'});
  await expect(third.getByRole('alert')).toContainText('samples a third time', {
    timeout: 30_000,
  });
  // What it says pushes the node below it down, never under it.
  const below = lab.getByRole('group', {name: 'VAE Decode “out”'});
  const said = await third.boundingBox();
  const under = await below.boundingBox();
  if (said && under && Math.abs(said.x - under.x) < said.width) {
    expect(under.y).toBeGreaterThanOrEqual(said.y + said.height);
  }
});

test('a hires fix draws in two passes, and masks have their own socket', async ({
  page,
  mode,
}) => {
  test.skip(mode === 'simple', 'The Lab is absent from Simple (above).');
  const lab = await openLab(page);
  await expect(
    lab.getByRole('button', {name: /Inpaint \(nodes\)/}),
  ).toBeVisible();
  await lab.getByRole('button', {name: /Hires fix \(nodes\)/}).click();
  await expect(lab.getByRole('textbox', {name: 'Workflow name'})).toHaveValue(
    'Hires fix (nodes)',
  );
  await expect(
    lab.getByRole('group', {name: 'Upscale Latent By “upscale”'}),
  ).toBeVisible();
  await lab.getByRole('button', {name: 'Run', exact: true}).click();
  // Drawn at the second pass's size, half again the first's, and kept
  // within the model's native square, which the result says.
  await expect(
    lab.getByRole('button', {
      name: 'Open the picture of “decode”, 512 × 512',
    }),
  ).toBeVisible({timeout: 30_000});
  await expect(
    lab
      .getByRole('group', {name: 'VAE Decode “decode”'})
      .getByText(
        'Drawn at 336 × 336, then 512 × 512: the second pass is kept ' +
          'within what FLUX.2 klein 4B draws well.',
      ),
  ).toBeVisible();

  // The legend says what a mask's socket looks like.
  await lab.getByRole('button', {name: 'Socket colours'}).click();
  await expect(
    lab.getByRole('list', {name: 'Socket colours'}).getByText('Mask'),
  ).toBeVisible();
  await page.keyboard.press('Escape');

  // ComfyUI's mask nodes are found by its names, under Mask in Advanced.
  await lab.getByRole('button', {name: 'Add a node'}).click();
  await lab.getByRole('radio', {name: 'Advanced'}).click();
  await lab.getByRole('combobox', {name: 'Find a node'}).fill('GrowMask');
  await expect(
    lab.getByRole('group', {name: 'Mask', exact: true}),
  ).toBeVisible();
  await page.keyboard.press('Enter');
  const grow = lab.getByRole('group', {name: 'Grow Mask “grow_mask”'});
  await expect(grow.getByLabel('Mask in', {exact: true})).toHaveAttribute(
    'data-socket',
    'mask',
  );
});

test('a Model Sampling node the model does not take is refused on it', async ({
  page,
  mode,
}) => {
  test.skip(mode === 'simple', 'The Lab is absent from Simple (above).');
  await openLab(page);
  const starters = (await (
    await page.request.get('/api/modules/lab/starters')
  ).json()) as {
    id: string;
    workflow: {
      nodes: Record<
        string,
        {type: string; inputs?: Record<string, unknown>; ui?: unknown}
      >;
    };
  }[];
  const {nodes} = starters.find(each => each.id === 'classic_nodes')!.workflow;
  nodes.shift = {
    type: 'sd.model_sampling_auraflow',
    inputs: {model: {from: 'checkpoint', output: 'model'}},
    ui: {x: 320, y: 900},
  };
  nodes.sampler.inputs = {
    ...nodes.sampler.inputs,
    model: {from: 'shift', output: 'model'},
  };
  const made = await page.request.post('/api/modules/lab/workflows', {
    data: {name: 'Shifted', nodes},
  });
  expect(made.ok()).toBe(true);
  await page.reload();
  const again = page.frameLocator('iframe[title="Module"]');
  await again.getByRole('button', {name: /^Shifted/}).click();
  await again.getByRole('button', {name: 'Run', exact: true}).click();

  const shift = again.getByRole('group', {
    name: 'Model Sampling AuraFlow “shift”',
  });
  await expect(shift.getByRole('alert')).toContainText(
    'Bloom’s engine runs FLUX.2 klein 4B’s schedule as it is, unshifted. ' +
      'Remove the node.',
    {timeout: 30_000},
  );
});

test('a wire is moved and removed by dragging its end', async ({
  page,
  mode,
}) => {
  test.skip(mode === 'simple', 'The Lab is absent from Simple (above).');
  await page.setViewportSize({width: 1440, height: 900});
  await openLab(page);
  const made = await page.request.post('/api/modules/lab/workflows', {
    data: {
      name: 'Two chats',
      nodes: {
        idea: {type: 'lab.text', inputs: {text: 'a fox'}, ui: {x: 0, y: 0}},
        first: {
          type: 'model.chat',
          inputs: {prompt: {from: 'idea', output: 'text'}},
          ui: {x: 400, y: 0},
        },
        second: {type: 'model.chat', ui: {x: 400, y: 320}},
      },
    },
  });
  expect(made.ok()).toBe(true);
  await page.reload();
  const lab = page.frameLocator('iframe[title="Module"]');
  await lab.getByRole('button', {name: /^Two chats/}).click();
  const wires = lab.locator('.react-flow__edge');
  await expect(wires).toHaveCount(1);
  const middle = async (where: ReturnType<FrameLocator['locator']>) => {
    const box = (await where.boundingBox())!;
    return {x: box.x + box.width / 2, y: box.y + box.height / 2};
  };
  const drag = async (to: {x: number; y: number}) => {
    const end = await middle(lab.locator('.react-flow__edgeupdater-target'));
    await page.mouse.move(end.x, end.y);
    await page.mouse.down();
    await page.mouse.move(to.x, to.y, {steps: 12});
    await page.mouse.up();
  };
  const into = (node: string) =>
    lab
      .getByRole('group', {name: `Chat “${node}”`})
      .getByLabel('Prompt in', {exact: true});

  // Onto another input that takes it: the wire moves there.
  await drag(await middle(into('second')));
  await expect(wires).toHaveCount(1);
  await expect(
    lab
      .getByRole('group', {name: 'Chat “second”'})
      .getByRole('button', {name: 'Disconnect Prompt'}),
  ).toBeAttached();
  await expect(
    lab
      .getByRole('group', {name: 'Chat “first”'})
      .getByRole('button', {name: 'Disconnect Prompt'}),
  ).toHaveCount(0);

  // Off into the canvas: the wire is gone.
  const canvas = (await lab.locator('.react-flow__pane').boundingBox())!;
  await drag({x: canvas.x + canvas.width - 40, y: canvas.y + 40});
  await expect(wires).toHaveCount(0);
});

test.describe('LoRAs', () => {
  // The stand-in's SDXL model takes the library's SDXL LoRA (Paper Cut,
  // from core's fake model manager, beside a FLUX.1 one); its default
  // painter, FLUX.2 klein 4B, takes LoRAs but the library has none for it;
  // SDXS takes none. Bound for the Lab alone, and chosen again after each
  // test, failed or not.
  test.afterEach(async ({page}) => {
    await page.request.delete('/api/v1/models/roles/lab.painter');
  });

  async function drawWithSdxl(page: Page) {
    const bound = await page.request.put('/api/v1/models/roles/lab.painter', {
      data: {variant: 'sdxl-e2e-q8'},
    });
    expect(bound.ok()).toBe(true);
  }

  async function addNodes(lab: FrameLocator, page: Page, names: string[]) {
    const add = lab.getByRole('button', {name: 'Add a node'});
    for (const name of names) {
      await add.click();
      // The menu keeps its set; these are all Advanced.
      await lab.getByRole('radio', {name: 'Advanced'}).click();
      await lab.getByRole('combobox', {name: 'Find a node'}).fill(name);
      await page.keyboard.press('Enter');
    }
  }

  test('Load LoRAs pick from the library and chain', async ({page, mode}) => {
    if (mode === 'simple') {
      await drawWithSdxl(page);
      await openLab(page);
      // Part of the Lab, which Simple does not show.
      await expect(page.locator('iframe[title="Module"]')).toHaveCount(0);
      await expect(page.getByText('Load LoRA')).toHaveCount(0);
      return;
    }
    await drawWithSdxl(page);
    const lab = await openLab(page);
    await lab.getByRole('button', {name: 'New workflow'}).click();
    // ComfyUI's class names find them.
    await addNodes(lab, page, ['Load Checkpoint', 'LoraLoader']);
    const first = lab.getByRole('group', {name: 'Load LoRA “load_lora”'});
    const second = lab.getByRole('group', {name: 'Load LoRA “load_lora_2”'});

    await first.getByRole('combobox', {name: 'LoRA'}).click();
    // SDXL's alone: the library's FLUX.1 one is not offered.
    const list = lab.getByRole('listbox');
    await expect(list.getByText('SDXL LoRAs in the library')).toBeVisible();
    await expect(list.getByRole('option')).toHaveText(['Paper Cut']);
    await lab.getByRole('option', {name: 'Paper Cut'}).click();
    await expect(first.getByRole('combobox', {name: 'LoRA'})).toHaveText(
      'Paper Cut',
    );
    // Its trigger words, a click from the clipboard.
    await expect(
      first
        .getByRole('group', {name: 'Trigger words'})
        .getByRole('button', {name: 'Copy “papercut”'}),
    ).toBeVisible();
    await expect(
      first.getByRole('button', {name: 'Find more LoRAs'}),
    ).toBeVisible();
    await first.getByRole('spinbutton', {name: 'Model strength'}).fill('0.8');
    await first.getByRole('spinbutton', {name: 'CLIP strength'}).fill('0.8');

    // From the keyboard: a node just added may lie over another.
    const press = async (control: ReturnType<typeof lab.getByRole>) => {
      await control.focus();
      await page.keyboard.press('Enter');
    };
    const connect = async (node: typeof first, input: string, from: RegExp) => {
      await press(
        node.getByRole('button', {name: `Connect ${input}`, exact: true}),
      );
      await press(lab.getByRole('menuitem', {name: from}));
    };
    await connect(first, 'Model', /^Load Checkpoint · Model/);
    await connect(first, 'CLIP', /^Load Checkpoint · CLIP/);
    await addNodes(lab, page, ['LoraLoader']);
    await expect(second).toBeVisible();
    await connect(second, 'Model', /^Load LoRA · Model/);
    await connect(second, 'CLIP', /^Load LoRA · CLIP/);
    await press(second.getByRole('combobox', {name: 'LoRA'}));
    await press(lab.getByRole('option', {name: 'Paper Cut'}));

    // Saved as ComfyUI chains them: each takes the one before.
    const link = (from: string, output: string) => ({from, output});
    await expect
      .poll(async () => {
        const [{id}] = (await (
          await page.request.get('/api/modules/lab/workflows')
        ).json()) as {id: string}[];
        const found = await page.request.get(
          `/api/modules/lab/workflows/${id}`,
        );
        const {nodes} = (await found.json()) as {
          nodes: Record<string, {inputs?: Record<string, unknown>}>;
        };
        return [nodes.load_lora?.inputs, nodes.load_lora_2?.inputs];
      })
      .toEqual([
        {
          model: link('load_checkpoint', 'model'),
          clip: link('load_checkpoint', 'clip'),
          lora_name: 'paper-cut',
          strength_model: 0.8,
          strength_clip: 0.8,
        },
        {
          model: link('load_lora', 'model'),
          clip: link('load_lora', 'clip'),
          lora_name: 'paper-cut',
        },
      ]);
  });

  test('a graph through a Load LoRA draws with the LoRA', async ({
    page,
    mode,
  }) => {
    test.skip(mode === 'simple', 'The Lab is absent from Simple (above).');
    await drawWithSdxl(page);
    await openLab(page);
    const starters = (await (
      await page.request.get('/api/modules/lab/starters')
    ).json()) as {
      id: string;
      workflow: {nodes: Record<string, {inputs?: Record<string, unknown>}>};
    }[];
    const {nodes} = starters.find(each => each.id === 'classic_nodes')!
      .workflow as {nodes: Record<string, Record<string, unknown>>};
    nodes.lora = {
      type: 'sd.load_lora_model_only',
      inputs: {
        model: {from: 'checkpoint', output: 'model'},
        lora_name: 'paper-cut',
        strength_model: 0.7,
      },
      ui: {x: 320, y: 900},
    };
    const sampler = nodes.sampler as {inputs: Record<string, unknown>};
    sampler.inputs = {
      ...sampler.inputs,
      model: {from: 'lora', output: 'model'},
    };
    const made = await page.request.post('/api/modules/lab/workflows', {
      data: {name: 'Papercut', nodes},
    });
    expect(made.ok()).toBe(true);
    // What the stand-in model manager was sent (e2e/models.py).
    const sent = async () =>
      (await (
        await page.request.get(`${process.env.BLOOM_MODELS_URL}/e2e/images`)
      ).json()) as {loras?: unknown}[];
    const before = (await sent()).length;
    await page.reload();
    const lab = page.frameLocator('iframe[title="Module"]');
    await lab.getByRole('button', {name: /^Papercut/}).click();
    await lab.getByRole('button', {name: 'Run', exact: true}).click();

    await expect
      .poll(async () => (await sent()).slice(before).map(each => each.loras), {
        timeout: 30_000,
      })
      .toEqual([[{id: 'paper-cut', strength: 0.7}]]);
  });

  test('a LoRA no longer in the library shows as missing', async ({
    page,
    mode,
  }) => {
    test.skip(mode === 'simple', 'The Lab is absent from Simple (above).');
    await drawWithSdxl(page);
    await openLab(page);
    const made = await page.request.post('/api/modules/lab/workflows', {
      data: {
        name: 'Gone',
        nodes: {
          only: {type: 'sd.load_lora_model_only', inputs: {lora_name: 'gone'}},
        },
      },
    });
    expect(made.ok()).toBe(true);
    await page.reload();
    const lab = page.frameLocator('iframe[title="Module"]');
    await lab.getByRole('button', {name: /^Gone/}).click();

    const only = lab.getByRole('group', {
      name: 'Load LoRA (model only) “only”',
    });
    await expect(only.getByRole('alert')).toContainText(
      '“gone” is no longer in the library.',
    );
    await expect(only.getByRole('combobox', {name: 'LoRA'})).toHaveText(
      'gone (missing)',
    );
  });

  test('a model whose family has no LoRAs yet is offered none', async ({
    page,
    mode,
  }) => {
    test.skip(mode === 'simple', 'The Lab is absent from Simple (above).');
    // The default painter, FLUX.2 klein 4B: the library's are SDXL and
    // FLUX.1.
    const lab = await openLab(page);
    await lab.getByRole('button', {name: 'New workflow'}).click();
    await addNodes(lab, page, ['Load LoRA']);

    const node = lab.getByRole('group', {name: 'Load LoRA “load_lora”'});
    await expect(node).toContainText(
      'The library has no FLUX.2 klein 4B LoRAs yet.',
    );
    await expect(node.getByRole('combobox', {name: 'LoRA'})).toHaveCount(0);
  });

  test('a model that takes no LoRAs says so', async ({page, mode}) => {
    test.skip(mode === 'simple', 'The Lab is absent from Simple (above).');
    const bound = await page.request.put('/api/v1/models/roles/lab.painter', {
      data: {variant: 'sdxs-512'},
    });
    expect(bound.ok()).toBe(true);
    const lab = await openLab(page);
    await lab.getByRole('button', {name: 'New workflow'}).click();
    await addNodes(lab, page, ['Load LoRA']);

    const node = lab.getByRole('group', {name: 'Load LoRA “load_lora”'});
    await expect(node).toContainText('The Lab’s image model takes no LoRAs.');
    await expect(node).toContainText('SDXS is a pruned SD 1.5');
    await expect(node.getByRole('combobox', {name: 'LoRA'})).toHaveCount(0);
  });
});

/**
 * Signs in a person whose role may open only `modules`, in `mode`, making
 * the role and the person the first time.
 */
async function personWith(
  baseURL: string | undefined,
  modules: string[],
  mode: string,
): Promise<{admin: APIRequestContext; person: APIRequestContext}> {
  const admin = await request.newContext({baseURL});
  expect((await admin.post('/api/v1/auth/login', {data: ADMIN})).ok()).toBe(
    true,
  );
  const roles = await admin.get('/api/v1/roles');
  const name = `Only ${modules.join(', ')}`;
  let role = ((await roles.json()) as {id: string; name: string}[]).find(
    each => each.name === name,
  );
  if (!role) {
    const made = await admin.post('/api/v1/roles', {
      data: {name, permissions: ['modules:read', 'modules:use'], modules},
    });
    expect(made.ok()).toBe(true);
    role = await made.json();
  }
  const enabled = await admin.post('/api/v1/modules/lab/enable', {
    timeout: 120_000,
  });
  expect(enabled.ok()).toBe(true);

  const person = await request.newContext({baseURL});
  const email = `only-${modules.join('-')}-${mode}@bloom.test`;
  const password = 'mode-test-password';
  if (
    !(await person.post('/api/v1/auth/login', {data: {email, password}})).ok()
  ) {
    const invitation = await admin.post('/api/v1/invitations', {
      data: {role_id: role!.id},
    });
    const {token} = await invitation.json();
    const joined = await person.post('/api/v1/invitations/accept', {
      data: {token, name: 'Ines Only', email, password},
    });
    expect(joined.ok()).toBe(true);
  }
  expect((await person.patch('/api/v1/auth/me', {data: {mode}})).ok()).toBe(
    true,
  );
  return {admin, person};
}

test('a role that may open the Lab uses it in either mode', async ({
  mode,
  baseURL,
}) => {
  const {admin, person} = await personWith(baseURL, ['lab'], mode);

  // Simple hides the Lab's page; its API answers the same as in Advanced.
  const listed = await person.get('/api/modules/lab/workflows');
  expect(listed.status()).toBe(200);
  expect(await listed.json()).toEqual([]);
  // The classic nodes too: what Simple hides is still the role's to use.
  const types = await person.get('/api/modules/lab/node-types');
  expect(types.status()).toBe(200);
  expect(
    ((await types.json()) as {type: string}[]).map(each => each.type),
  ).toContain('sd.sampler');
  // And the LoRAs a Load LoRA offers.
  expect((await person.get('/api/modules/lab/loras')).status()).toBe(200);
  await person.dispose();
  await admin.dispose();
});

test('a role that may not open the Lab is refused in either mode', async ({
  mode,
  baseURL,
}) => {
  const {admin, person} = await personWith(baseURL, ['images'], mode);

  // The same answer in Simple and Advanced: the mode only changes what
  // is shown, never what may be done.
  for (const [method, path] of [
    ['GET', '/api/modules/lab/workflows'],
    ['POST', '/api/modules/lab/workflows'],
    ['GET', '/api/modules/lab/gallery'],
    ['GET', '/api/modules/lab/node-types'],
    ['GET', '/api/modules/lab/loras'],
    // Running classic nodes, which Simple never shows, is refused alike.
    ['POST', '/api/modules/lab/workflows/any/runs'],
  ]) {
    const response = await person.fetch(path, {
      method,
      data: method === 'POST' ? {name: 'Mine', nodes: {}} : undefined,
    });
    expect(response.status(), `${method} ${path}`).toBe(404);
    expect((await response.json()).code).toBe('module_not_found');
  }
  await person.dispose();
  await admin.dispose();
});
