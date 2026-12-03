'use client';

import { AlertTriangle, Info } from 'lucide-react';

export const IMAGE_UPLOAD_REQUIREMENT =
  '图片宽高比须在 1:4 ~ 4:1 之间；长边不超过 2560、短边不超过 1440（最大 2560×1440）；文件不超过 20MB。';

// 与 backend/core/image_upload_validation.py 的 MAX_IMAGE_BYTES 保持一致。
const MAX_IMAGE_BYTES = 20 * 1024 * 1024;

/** 校验本地图片尺寸；失败返回可直接展示给用户的错误文案。 */
export function validateImageFile(file: File): Promise<void> {
  return new Promise((resolve, reject) => {
    if (file.size > MAX_IMAGE_BYTES) {
      reject(new Error(IMAGE_UPLOAD_REQUIREMENT));
      return;
    }
    const objectUrl = URL.createObjectURL(file);
    const image = new Image();
    image.onload = () => {
      URL.revokeObjectURL(objectUrl);
      const width = image.naturalWidth;
      const height = image.naturalHeight;
      const longEdge = Math.max(width, height);
      const shortEdge = Math.min(width, height);
      const aspect = width / height;
      if (!width || !height || aspect < 1 / 4 || aspect > 4) {
        reject(new Error(IMAGE_UPLOAD_REQUIREMENT));
        return;
      }
      if (longEdge > 2560 || shortEdge > 1440) {
        reject(new Error(IMAGE_UPLOAD_REQUIREMENT));
        return;
      }
      resolve();
    };
    image.onerror = () => {
      URL.revokeObjectURL(objectUrl);
      reject(new Error('上传文件不是有效图片'));
    };
    image.src = objectUrl;
  });
}

/** 上传图片按钮的悬浮规格提示；父元素需要 relative group。 */
export function ImageUploadSpecHint({ align = 'right' }: { align?: 'left' | 'right' }) {
  return (
    <div
      role="tooltip"
      className={`pointer-events-none absolute bottom-full z-[80] mb-2 w-64 rounded-xl border border-gray-200 bg-white p-3 text-left opacity-0 shadow-lg transition-opacity duration-150 group-hover:opacity-100 group-focus-within:opacity-100 ${
        align === 'left' ? 'left-0' : 'right-0'
      }`}
    >
      <div className="flex items-start gap-2">
        <Info className="mt-0.5 h-3.5 w-3.5 flex-shrink-0 text-blue-500" />
        <div>
          <p className="text-xs font-semibold text-gray-700">上传图片要求</p>
          <p className="mt-1 text-[11px] leading-relaxed text-gray-500">{IMAGE_UPLOAD_REQUIREMENT}</p>
        </div>
      </div>
    </div>
  );
}

/** 图片上传失败弹窗，视觉与「确认剧本」弹窗保持一致。 */
export function ImageUploadErrorDialog({
  message,
  onClose,
}: {
  message: string;
  onClose: () => void;
}) {
  return (
    <div
      className="fixed inset-0 z-[100] flex items-center justify-center bg-black/50 p-4 backdrop-blur-sm"
      onMouseDown={event => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="image-upload-error-title"
        className="w-[min(480px,calc(100vw-2rem))] rounded-2xl bg-white p-6 shadow-2xl"
      >
        <div className="mb-4 flex items-center gap-3 border-b border-gray-100 pb-4">
          <div className="flex h-10 w-10 flex-shrink-0 items-center justify-center rounded-full bg-amber-50 text-amber-600">
            <AlertTriangle className="h-5 w-5" />
          </div>
          <div>
            <h3 id="image-upload-error-title" className="text-lg font-bold text-gray-800">
              图片不符合上传要求
            </h3>
            <p className="mt-0.5 text-xs text-gray-400">请调整图片后重新上传</p>
          </div>
        </div>
        <div className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm font-medium leading-relaxed text-amber-800">
          {message || IMAGE_UPLOAD_REQUIREMENT}
        </div>
        <div className="mt-6 flex justify-end">
          <button
            type="button"
            autoFocus
            onClick={onClose}
            className="rounded-xl bg-blue-600 px-6 py-2.5 text-sm font-bold text-white shadow-md transition-colors hover:bg-blue-700"
          >
            知道了
          </button>
        </div>
      </div>
    </div>
  );
}
