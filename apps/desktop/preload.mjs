import { contextBridge } from 'electron'

contextBridge.exposeInMainWorld('pdoDesktop', {
  host: 'electron',
})
