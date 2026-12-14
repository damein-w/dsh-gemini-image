/**
 * Gemini web image generation as one model-facing tool.
 *
 * The actual browser driving lives in `scripts/gemini_image.py`, a stdlib-only
 * Python driver over the Chrome DevTools Protocol. This module owns what the
 * driver cannot: locating the interpreter, resolving the working directory,
 * enforcing the bundled script path, and routing the produced raster through
 * `ctx.attachments` so the image lands in the conversation like any upload.
 *
 * Every run prints one JSON line, which is the whole contract between the two
 * halves. A non-zero exit without JSON is a driver crash and is surfaced as a
 * tool error.
 *
 * @module @local/dsh-gemini-image
 */

import { spawn } from 'node:child_process'
import { mkdir, readFile, stat } from 'node:fs/promises'
import { existsSync } from 'node:fs'
import { dirname, isAbsolute, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

export const name = 'tool-gemini-image'

/** The plugin needs the tool registry and attachment storage. */
export const inject = ['tools', 'attachments']

const HERE = dirname(fileURLToPath(import.meta.url))
const SCRIPT = join(HERE, 'scripts', 'gemini_image.py')

/**
 * Normalize the loader row config.
 * @param {Record<string, unknown> | undefined} raw - the loader row config.
 * @returns {{ python: string, chromePath: string, profileDir: string, port: number, outputDir: string, timeoutMs: number }} resolved values.
 */
function resolveConfig(raw) {
  const config = raw ?? {}
  return {
    python: typeof config.python === 'string' && config.python.length > 0 ? config.python : 'python3',
    chromePath: typeof config.chromePath === 'string' ? config.chromePath : '',
    profileDir: typeof config.profileDir === 'string' ? config.profileDir : '',
    port: Number.isInteger(config.port) && config.port > 0 ? config.port : 9333,
    outputDir: typeof config.outputDir === 'string' ? config.outputDir : '',
    timeoutMs: Number.isInteger(config.timeoutMs) && config.timeoutMs > 0 ? config.timeoutMs : 420_000,
  }
}

/**
 * Compile an author-side parameter map into an object-rooted JSON Schema.
 * @param {Record<string, object>} spec - property map; `required: true` is lifted.
 * @returns {{ type: 'object', properties: object, required?: string[] }} the schema.
 */
function parametersToJsonSchema(spec) {
  const properties = {}
  const required = []
  for (const [key, property] of Object.entries(spec)) {
    const { required: isRequired, ...rest } = property
    if (isRequired === true) required.push(key)
    properties[key] = rest
  }
  const schema = { type: 'object', properties }
  if (required.length > 0) schema.required = required
  return schema
}

/**
 * Sniff the raster format from magic bytes.
 * @param {Uint8Array} data - file bytes.
 * @returns {{ mediaType: string, extension: string }} attachment-ready values.
 */
function mediaTypeOf(data) {
  if (data.length > 8 && data[0] === 0x89 && data[1] === 0x50 && data[2] === 0x4e && data[3] === 0x47) {
    return { mediaType: 'image/png', extension: 'png' }
  }
  if (data.length > 3 && data[0] === 0xff && data[1] === 0xd8 && data[2] === 0xff) {
    return { mediaType: 'image/jpeg', extension: 'jpg' }
  }
  if (data.length > 12 && data[0] === 0x52 && data[1] === 0x49 && data[2] === 0x46 && data[3] === 0x46) {
    return { mediaType: 'image/webp', extension: 'webp' }
  }
  return { mediaType: 'image/png', extension: 'png' }
}

/**
 * Turn a caller-supplied name into a safe file-name stem.
 * @param {string} source - preferred stem.
 * @returns {string} a lowercase, path-free stem.
 */
function toStem(source) {
  const cleaned = String(source)
    .toLowerCase()
    .replace(/[^a-z0-9-]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 60)
  return cleaned.length > 0 ? cleaned : `image-${Date.now()}`
}

/**
 * Run the driver and parse its single JSON line.
 * @param {ReturnType<typeof resolveConfig>} config - resolved row config.
 * @param {string[]} argv - driver arguments.
 * @param {string} cwd - working directory for relative paths.
 * @param {AbortSignal} signal - caller cancellation.
 * @returns {Promise<Record<string, unknown>>} the driver result.
 */
function runDriver(config, argv, cwd, signal) {
  const env = { ...process.env, PYTHONUNBUFFERED: '1', GEMINI_IMAGE_PORT: String(config.port) }
  if (config.chromePath.length > 0) env.GEMINI_IMAGE_CHROME = config.chromePath
  if (config.profileDir.length > 0) env.GEMINI_IMAGE_PROFILE = config.profileDir

  return new Promise((resolvePromise, rejectPromise) => {
    const child = spawn(config.python, [SCRIPT, ...argv], { cwd, env, stdio: ['ignore', 'pipe', 'pipe'] })
    let stdout = ''
    let stderr = ''
    const timer = setTimeout(() => child.kill('SIGKILL'), config.timeoutMs)
    const onAbort = () => child.kill('SIGKILL')
    signal?.addEventListener('abort', onAbort, { once: true })

    child.stdout.on('data', chunk => { stdout += chunk.toString() })
    child.stderr.on('data', chunk => { stderr += chunk.toString() })
    child.on('error', error => {
      clearTimeout(timer)
      signal?.removeEventListener('abort', onAbort)
      rejectPromise(new Error(`could not start ${config.python}: ${error.message}`))
    })
    child.on('close', code => {
      clearTimeout(timer)
      signal?.removeEventListener('abort', onAbort)
      const line = stdout.trim().split('\n').filter(Boolean).pop()
      if (line) {
        try {
          resolvePromise(JSON.parse(line))
          return
        } catch {
          // Fall through to the diagnostic below.
        }
      }
      rejectPromise(new Error(
        `gemini driver exited with ${code}: ${(stderr.trim() || stdout.trim()).slice(-600) || 'no output'}`))
    })
  })
}

/**
 * Resolve where generated files are written for this call.
 * @param {Record<string, unknown>} config - resolved row config.
 * @param {any} exec - tool execution context.
 * @returns {string} an absolute output directory.
 */
function outputDirectory(config, exec) {
  if (config.outputDir.length > 0) return isAbsolute(config.outputDir) ? config.outputDir : resolve(config.outputDir)
  const sessionCwd = typeof exec?.cwd === 'string' && exec.cwd.length > 0 ? exec.cwd : process.cwd()
  return join(sessionCwd, 'generated-images')
}

/**
 * Register the `generate_image` and `edit_image` tools.
 * @param {any} ctx - registrant context carrying tools and attachments.
 * @param {Record<string, unknown>} rawConfig - interpreter, browser, and path defaults.
 */
export function apply(ctx, rawConfig) {
  const config = resolveConfig(rawConfig)

  const describeFailure = result => {
    const reason = typeof result.error === 'string' ? result.error : 'unknown driver failure'
    const hint = reason.includes('signed out') || reason.includes('signed')
      ? ' The dedicated browser profile needs a one-time Google sign-in; open the profile listed in the plugin detail page and sign in.'
      : ''
    return new Error(`gemini image: ${reason}.${hint}`.replace('..', '.'))
  }

  const finish = async result => {
    const path = String(result.path ?? '')
    if (path.length === 0) throw new Error('gemini image: the driver reported no output file')
    const data = new Uint8Array(await readFile(path))
    const { mediaType, extension } = mediaTypeOf(data)
    const target = path.endsWith(`.${extension}`) ? path : `${path.slice(0, path.lastIndexOf('.'))}.${extension}`
    const attachments = ctx.get?.('attachments') ?? ctx.attachments
    const [ref] = await attachments.saveImages([{
      data,
      mediaType,
      name: target.split(/[\\/]/).pop(),
    }])
    return {
      attachmentId: ref.attachmentId,
      path,
      mediaType,
      bytes: data.byteLength,
      width: Number(result.width ?? 0),
      height: Number(result.height ?? 0),
      conversationId: String(result.conversationId ?? ''),
    }
  }

  const outputSchema = {
    type: 'object',
    additionalProperties: false,
    required: ['attachmentId', 'path', 'mediaType', 'bytes', 'width', 'height', 'conversationId'],
    properties: {
      attachmentId: { type: 'string' },
      path: { type: 'string' },
      mediaType: { type: 'string' },
      bytes: { type: 'integer' },
      width: { type: 'integer' },
      height: { type: 'integer' },
      conversationId: { type: 'string' },
    },
  }

  const render = (_args, value) => [{
    type: 'text',
    text: `Generated ${value.width}x${value.height} ${value.mediaType} (${Math.round(value.bytes / 1024)} KiB) and saved it to ${value.path}.`,
  }]

  ctx.tools.register({
    name: 'generate_image',
    description:
      'Generate an image from a text prompt through a signed-in Gemini web session and return it in the conversation. '
      + 'Use it for pictures, illustrations, icons, posters, or scenes. It never edits an image the user already sent; '
      + 'use edit_image for that. Each call spends one generation on the configured account.',
    parameters: parametersToJsonSchema({
      prompt: {
        type: 'string',
        required: true,
        description: 'What the image should show, including subject, style, composition, lighting, and any text to render.',
      },
      name: {
        type: 'string',
        description: 'Short file-name stem, such as "red-fox". Derived from a timestamp when omitted.',
      },
    }),
    output: { schema: outputSchema, render },
    async execute(args, exec) {
      if (!existsSync(SCRIPT)) throw new Error('gemini image: bundled driver script is missing')
      const dir = outputDirectory(config, exec)
      await mkdir(dir, { recursive: true })
      const file = join(dir, `${toStem(args.name ?? `gemini-${Date.now()}`)}.png`)
      const result = await runDriver(config, ['new', args.prompt, file], dir, exec.signal)
      if (result.ok !== true) throw describeFailure(result)
      return finish(result)
    },
    presentCall: args => ({
      card: 'generic',
      title: 'Generate image',
      kind: 'other',
      rawInput: { prompt: args.prompt },
    }),
  })

  ctx.tools.register({
    name: 'edit_image',
    description:
      'Edit the most recent image of the current Gemini conversation, or one the user supplied, by continuing that same '
      + 'conversation so style, composition, and lighting stay consistent. Use it for "remove this", "change the colors", '
      + '"make it night". Prefer it over generate_image when the request refers to an existing picture.',
    parameters: parametersToJsonSchema({
      prompt: {
        type: 'string',
        required: true,
        description: 'The change to make. Name exactly what stays unchanged, such as "keep everything else identical".',
      },
      image: {
        type: 'string',
        description: 'Absolute path of a local image to attach before editing, for a picture that is not already in the conversation.',
      },
      conversationId: {
        type: 'string',
        description: 'Conversation to continue. Defaults to the most recent one this plugin generated in.',
      },
      name: {
        type: 'string',
        description: 'Short file-name stem for the result.',
      },
    }),
    output: { schema: outputSchema, render },
    async execute(args, exec) {
      if (!existsSync(SCRIPT)) throw new Error('gemini image: bundled driver script is missing')
      const dir = outputDirectory(config, exec)
      await mkdir(dir, { recursive: true })
      const file = join(dir, `${toStem(args.name ?? `gemini-edit-${Date.now()}`)}.png`)
      const argv = ['follow', args.prompt, file]
      if (typeof args.conversationId === 'string' && args.conversationId.length > 0) {
        argv.push('--conv', args.conversationId)
      }
      if (typeof args.image === 'string' && args.image.length > 0) {
        const probe = await stat(args.image).catch(() => null)
        if (probe === null || !probe.isFile()) throw new Error(`gemini image: ${args.image} is not a readable file`)
        argv.push('--upload', args.image)
      }
      const result = await runDriver(config, argv, dir, exec.signal)
      if (result.ok !== true) throw describeFailure(result)
      return finish(result)
    },
    presentCall: args => ({
      card: 'generic',
      title: 'Edit image',
      kind: 'other',
      rawInput: { prompt: args.prompt, image: args.image ?? '' },
    }),
  })
}
