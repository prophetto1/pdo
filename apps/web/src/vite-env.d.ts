/// <reference types="vite/client" />

declare module '*.svg?raw' {
  const content: string
  export default content
}

interface ImportMetaEnv {
  readonly VITE_PDO_API_ORIGIN?: string
}

declare module '@fontsource-variable/crimson-pro'
declare module '@fontsource-variable/dm-sans'
declare module '@fontsource-variable/fira-code'
declare module '@fontsource-variable/geist'
declare module '@fontsource-variable/lora'
declare module '@fontsource-variable/merriweather'
declare module '@fontsource-variable/open-sans'
declare module '@fontsource-variable/outfit'
declare module '@fontsource-variable/roboto'
declare module '@fontsource-variable/source-serif-4'
declare module '@fontsource-variable/space-grotesk'
