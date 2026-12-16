declare module 'mammoth' {
  export interface MammothConversionResult {
    value: string
    messages: unknown[]
  }

  export function convertToHtml(
    input: { arrayBuffer: ArrayBuffer },
    options?: { externalFileAccess?: boolean },
  ): Promise<MammothConversionResult>
}
