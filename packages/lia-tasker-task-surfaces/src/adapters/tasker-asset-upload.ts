import React, {
  createContext,
  type PropsWithChildren,
  useCallback,
  useContext,
} from "react";
import type { TaskerAssetUploadHandler, TaskerAssetUploadInput } from "../project-tasks-contract";
export type { TaskerAssetUploadHandler, TaskerAssetUploadInput, TaskerAssetUploadSurface } from "../project-tasks-contract";

const allowedImageMimeTypes = new Set([
  "image/apng",
  "image/avif",
  "image/gif",
  "image/heic",
  "image/heif",
  "image/jpeg",
  "image/jpg",
  "image/png",
  "image/svg+xml",
  "image/webp",
]);

export type TaskerAssetUploadResult = {
  url: string;
  alt: string;
  filename: string;
  kind: "image" | "attachment";
  mimeType: string;
  size: number;
};

export const TaskerAssetUploadContext =
  createContext<TaskerAssetUploadHandler | null>(null);

export function TaskerAssetUploadProvider({
  children,
  uploader,
}: PropsWithChildren<{
  uploader?: TaskerAssetUploadHandler | null;
}>) {
  return React.createElement(
    TaskerAssetUploadContext.Provider,
    { value: uploader ?? null },
    children,
  );
}

export function isSupportedImageFile(file: File) {
  return allowedImageMimeTypes.has(file.type.toLowerCase());
}

export function isSupportedTaskAsset(file: File) {
  return file.size > 0;
}

export function getImageAltText(filename: string) {
  return filename
    .replace(/\.[^/.]+$/, "")
    .replace(/[-_]+/g, " ")
    .trim();
}

export async function uploadTaskImage(
  input: TaskerAssetUploadInput,
  uploader: TaskerAssetUploadHandler | null = null,
): Promise<TaskerAssetUploadResult> {
  if (!isSupportedImageFile(input.file) && !isSupportedTaskAsset(input.file)) {
    throw new Error("Only non-empty file uploads are supported.");
  }
  if (!uploader) {
    throw new Error("Task asset uploads are unavailable in this Lia project.");
  }

  const asset = await uploader(input);
  const filename = input.file.name || "file";
  return {
    url: asset.url,
    alt: getImageAltText(input.file.name || "image"),
    filename,
    kind: isSupportedImageFile(input.file) ? "image" : "attachment",
    mimeType: input.file.type,
    size: input.file.size,
  };
}

export function useTaskerAssetUpload() {
  const uploader = useContext(TaskerAssetUploadContext);
  return useCallback(
    (input: TaskerAssetUploadInput) => uploadTaskImage(input, uploader),
    [uploader],
  );
}
