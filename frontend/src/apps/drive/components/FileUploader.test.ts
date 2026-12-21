import { createApp, nextTick, reactive } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Dropzone from 'dropzone'

const state = vi.hoisted(() => ({
  events: new Map<string, (...args: any[]) => void>(),
  addUpload: vi.fn(),
  updateUpload: vi.fn(),
  emit: vi.fn(),
}))

const route = reactive({ name: 'drive-Folder' })
vi.mock('vue-router', () => ({ useRoute: () => route }))
vi.mock('@/apps/drive/data/uploads', () => ({
  addUpload: state.addUpload,
  updateUpload: state.updateUpload,
}))
vi.mock('@/apps/drive/data/currentFolder', () => ({
  currentFolder: { value: { name: 'current-folder' } },
}))
vi.mock('@/apps/drive/resources/files', () => ({
  storageBar: { fetch: vi.fn() },
}))
vi.mock('@/apps/drive/utils/useEmitter', () => ({
  useEmitter: (name: string, callback: (...args: any[]) => void) =>
    state.events.set(name, callback),
}))

import FileUploader from './FileUploader.vue'

let app: ReturnType<typeof createApp> | undefined

function mountUploader(shell: 'desktop' | 'mobile' | 'pane' = 'desktop') {
  // ScrollArea's viewport contains an intrinsic-height wrapper. Blank viewport
  // space is outside #dropzone when a folder has few or no rows.
  document.body.innerHTML = `
    <aside id="sidebar"></aside>
    <main data-slot="${shell}-shell">
      <div ${shell === 'pane' ? '' : 'data-slot="scroll-area-viewport"'} id="viewport">
        <div style="display: table; min-width: 100%">
          <div id="dropzone"><div id="toolbar"></div><div id="rows"></div></div>
        </div>
      </div>
    </main>
    <div id="uploader"></div>
    <div id="outside"></div>`
  app = createApp(FileUploader)
  app.provide('emitter', { emit: state.emit })
  app.mount('#uploader')
  return Dropzone.instances[Dropzone.instances.length - 1] as Dropzone
}

function drag(target: string, type: string, files: File[] = []) {
  const event = new Event(type, { bubbles: true, cancelable: true })
  Object.defineProperty(event, 'dataTransfer', {
    value: { types: files.length ? ['Files'] : ['text/plain'], files, items: [] },
  })
  document.querySelector(target)!.dispatchEvent(event)
  return event
}

beforeEach(() => {
  state.events.clear()
  vi.clearAllMocks()
  route.name = 'drive-Folder'
  // Exercise Dropzone's actual listeners and queue without issuing HTTP writes.
  vi.spyOn(Dropzone.prototype, 'processQueue').mockImplementation(() => {})
})

afterEach(() => {
  app?.unmount()
  app = undefined
  document.body.innerHTML = ''
  vi.restoreAllMocks()
})

describe('Drive file drop surface', () => {
  it.each(['desktop', 'mobile'] as const)(
    'accepts files in blank %s viewport space outside the content wrapper',
    (shell) => {
      const uploader = mountUploader(shell)
      const file = new File(['synthetic bytes'], 'sample.txt')
      expect(drag('#viewport', 'dragover', [file]).defaultPrevented).toBe(true)
      drag('#viewport', 'dragenter', [file])
      expect(document.querySelector('#viewport')!.classList.contains('file-drag')).toBe(true)
      drag('#viewport', 'drop', [file])
      expect(uploader.files).toHaveLength(1)
      expect(uploader.files[0].parent).toBe('current-folder')
      expect(state.addUpload).toHaveBeenCalledTimes(1)
      expect(document.querySelector('#viewport')!.classList.contains('file-drag')).toBe(false)
      expect(uploader.options.url).toBe('/api/method/suite.drive.api.files.upload_file')
    },
  )

  it.each(['#toolbar', '#rows'])('queues a file exactly once when dropped on %s', (target) => {
    const uploader = mountUploader()
    drag(target, 'drop', [new File(['bytes'], 'sample.txt')])
    expect(uploader.files).toHaveLength(1)
    expect(state.addUpload).toHaveBeenCalledTimes(1)
  })

  it('keeps the wrapper as the drop surface in a non-scrolling pane', () => {
    const uploader = mountUploader('pane')
    drag('#viewport', 'drop', [new File(['outside'], 'outside.txt')])
    expect(uploader.files).toHaveLength(0)
    drag('#rows', 'drop', [new File(['inside'], 'inside.txt')])
    expect(uploader.files).toHaveLength(1)
  })

  it('does not capture the sidebar, outside content, or internal text drags', () => {
    const uploader = mountUploader()
    for (const target of ['#sidebar', '#outside']) {
      expect(drag(target, 'dragover', [new File(['bytes'], 'sample.txt')]).defaultPrevented)
        .toBe(false)
      drag(target, 'drop', [new File(['bytes'], 'sample.txt')])
    }
    drag('#viewport', 'dragenter')
    drag('#viewport', 'drop')
    expect(uploader.files).toHaveLength(0)
    expect(document.querySelector('.file-drag')).toBeNull()
  })

  it('preserves file and folder picker commands', () => {
    const uploader = mountUploader()
    const click = vi.spyOn(uploader.hiddenFileInput, 'click').mockImplementation(() => {})
    state.events.get('uploadFolder')!()
    expect(uploader.hiddenFileInput.hasAttribute('webkitdirectory')).toBe(true)
    state.events.get('uploadFile')!()
    expect(uploader.hiddenFileInput.hasAttribute('webkitdirectory')).toBe(false)
    expect(click).toHaveBeenCalledTimes(2)
  })

  it('disables drops in file previews and restores them on return', async () => {
    const uploader = mountUploader()
    route.name = 'drive-File'
    await nextTick()
    drag('#viewport', 'drop', [new File(['bytes'], 'preview.txt')])
    expect(uploader.files).toHaveLength(0)
    route.name = 'drive-Folder'
    await nextTick()
    drag('#viewport', 'drop', [new File(['bytes'], 'folder.txt')])
    expect(uploader.files).toHaveLength(1)
  })

  it('removes viewport listeners when the uploader unmounts', () => {
    const uploader = mountUploader()
    app!.unmount()
    app = undefined
    drag('#viewport', 'drop', [new File(['bytes'], 'sample.txt')])
    expect(uploader.files).toHaveLength(0)
    expect(state.addUpload).not.toHaveBeenCalled()
  })
})
