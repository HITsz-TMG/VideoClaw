'use client';

import { useState, useEffect, useRef, DragEvent } from 'react';
import { Sparkles, Image, Video, MessageSquare, Zap, Loader2, Copy, Check, Trash2, X, FolderOpen, Upload, Hexagon } from 'lucide-react';
import { useSearchParams } from 'next/navigation';
import { VIDEO_RATIOS, VIDEO_RESOLUTIONS, type ModelOption, type ProviderGroup } from '@/config/models';
import BrandHeader from '@/components/BrandHeader';
import { DIRECT_API_BASE, fetchSandboxTask, fetchSandboxTasks, uploadMedia, type SandboxTask } from '@/lib/workflowApi';
import { VideoCancelFence, VideoPollCoordinator } from '@/lib/sandboxVideoPolling.mjs';
import { resolveSandboxDeepLink } from '@/lib/sandboxDeepLink.mjs';
import { fetchModelGroupsByType, fetchVideoModelGroupsByAbility } from '@/lib/modelRegistry';
import {
  ImageUploadErrorDialog,
  ImageUploadSpecHint,
  validateImageFile,
} from '@/components/ImageUploadRules';

import { apiFetch } from "@/lib/identityGuard";
import { mediaUrl } from "@/lib/basePath";
import { fetchVideoJob, fetchVideoProfiles, type VideoJobView, type VideoProfile } from "@/lib/videoPools";
// 辅助函数：将后端媒体路径转换为同源 + 部署前缀的 URL（见 lib/basePath）
const toMediaUrl = (path: string) => {
  if (!path) return '';
  // 已含 /code/ 的路径（相对、带前导斜杠或带域名的绝对地址）统一归一化
  if (path.includes('/code/')) return mediaUrl(path);
  // 相对路径添加 /code/ 前缀（result/xxx 格式，兼容带前导斜杠）
  if (path.startsWith('result/')) return mediaUrl(`/code/${path}`);
  if (path.startsWith('/result/')) return mediaUrl(`/code${path}`);
  return mediaUrl(`/code/result/${path}`);
};

/** 兜底复制：非安全上下文（http 内网）或 clipboard 被拒（NotAllowedError）时使用。 */
function copyWithExecCommand(text: string): boolean {
  const textarea = document.createElement('textarea');
  textarea.value = text;
  textarea.style.position = 'fixed';
  textarea.style.opacity = '0';
  document.body.appendChild(textarea);
  textarea.select();
  let ok = false;
  try {
    ok = document.execCommand('copy');
  } catch {
    ok = false;
  }
  document.body.removeChild(textarea);
  return ok;
}

async function readJsonResponse(resp: Response) {
  const text = await resp.text();
  if (!text.trim()) {
    if (!resp.ok) throw new Error(`请求失败：${resp.status}`);
    return {};
  }
  try {
    return JSON.parse(text);
  } catch {
    const preview = text.replace(/\s+/g, ' ').slice(0, 160);
    throw new Error(resp.ok ? `接口返回了非 JSON 内容：${preview}` : `请求失败：${resp.status} ${preview}`);
  }
}

// 工具类型
type ToolType = 'llm' | 'vlm' | 't2i' | 'i2i' | 'video';

const EMPTY_MODEL_GROUPS: Record<ToolType, ProviderGroup[]> = {
  llm: [],
  vlm: [],
  t2i: [],
  i2i: [],
  video: [],
};

const VIDEO_DURATIONS = [
  { id: 5, label: '5s' },
  { id: 10, label: '10s' },
  { id: 15, label: '15s' },
];

interface Tool {
  id: ToolType;
  name: string;
  description: string;
  icon: React.ReactNode;
}

const tools: Tool[] = [
  { id: 'llm', name: 'LLM 对话', description: '文字生成', icon: <MessageSquare className="w-5 h-5" /> },
  { id: 'vlm', name: '图片理解', description: '分析图片内容', icon: <Image className="w-5 h-5" /> },
  { id: 't2i', name: '文生图', description: '文字生成图片', icon: <Sparkles className="w-5 h-5" /> },
  { id: 'i2i', name: '图生图', description: '图片风格转换', icon: <Zap className="w-5 h-5" /> },
  { id: 'video', name: '视频生成', description: '图生视频/文生视频', icon: <Video className="w-5 h-5" /> },
];

// 历史记录类型
interface ActiveVideoJob {
  job_id: string;
  record_id: string;
  submission_id?: string;
  state: string;
  dispatch_phase?: string;
  error_detail?: unknown;
}

interface HistoryRecord {
  id: string;
  tool: string;
  model: string;
  input: {
    prompt?: string;
    images?: string[];
    reference_image?: string;
    audio_url?: string;
    reference_videos?: string[];
    ratio?: string;
    resolution?: string;
    duration?: number;
  };
  output?: {
    response?: string;
    images?: string[];
    video?: string;
    video_path?: string;
  };
  created_at: string;
}

function SandboxOutput({ output }: { output?: HistoryRecord['output'] | null }) {
  if (!output) return null;
  return (
    <div className="space-y-4">
      {output.response && (
        <pre className="text-sm text-gray-700 whitespace-pre-wrap break-words max-h-96 overflow-y-auto">
          {output.response}
        </pre>
      )}
      {output.images && output.images.length > 0 && (
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          {output.images.map((img, i) => (
            <a key={i} href={toMediaUrl(img)} target="_blank" rel="noopener noreferrer" className="group block rounded-xl border border-gray-200 bg-white overflow-hidden">
              <img src={toMediaUrl(img)} alt={`output-${i}`} className="w-full h-56 object-contain bg-gray-50" />
              <div className="px-3 py-2 text-xs text-gray-500 group-hover:text-indigo-600 border-t border-gray-100">查看图片</div>
            </a>
          ))}
        </div>
      )}
      {output.video_path && (
        <div className="rounded-xl border border-gray-200 bg-white overflow-hidden">
          <video src={toMediaUrl(output.video_path)} controls className="w-full max-h-[28rem] bg-black object-contain" />
          <div className="px-3 py-2 border-t border-gray-100">
            <a href={toMediaUrl(output.video_path)} target="_blank" rel="noopener noreferrer" className="text-sm text-indigo-600 hover:underline">
              查看视频
            </a>
          </div>
        </div>
      )}
    </div>
  );
}

// 图片上传组件
function ImageUploader({
  value,
  onChange,
  required,
  label,
}: {
  value: string;
  onChange: (url: string) => void;
  required?: boolean;
  label: string;
}) {
  const [isDragging, setIsDragging] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [inputMode, setInputMode] = useState<'url' | 'file'>('file');
  const [previewUrl, setPreviewUrl] = useState('');
  const fileInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    return () => {
      if (previewUrl) URL.revokeObjectURL(previewUrl);
    };
  }, [previewUrl]);

  const handleDragOver = (e: DragEvent) => {
    e.preventDefault();
    setIsDragging(true);
  };

  const handleDragLeave = (e: DragEvent) => {
    e.preventDefault();
    setIsDragging(false);
  };

  const handleDrop = async (e: DragEvent) => {
    e.preventDefault();
    setIsDragging(false);

    const files = e.dataTransfer.files;
    if (files.length > 0) {
      await uploadFile(files[0]);
    }
  };

  const handleFileSelect = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = e.target.files;
    if (files && files.length > 0) {
      await uploadFile(files[0]);
    }
  };

  const uploadFile = async (file: File) => {
    if (!file.type.startsWith('image/')) {
      setUploadError('请选择图片文件');
      return;
    }
    setUploadError(null);
    try {
      await validateImageFile(file);
    } catch (error) {
      setUploadError(error instanceof Error ? error.message : '图片不符合上传要求');
      return;
    }

    setUploading(true);
    try {
      const result = await uploadMedia(file);
      setPreviewUrl(current => {
        if (current) URL.revokeObjectURL(current);
        return URL.createObjectURL(file);
      });
      onChange(result.file_path);
    } catch (e) {
      setUploadError(e instanceof Error ? e.message : '上传失败');
    } finally {
      setUploading(false);
    }
  };

  // 判断是否为 URL
  const isUrl = value.startsWith('http://') || value.startsWith('https://');

  return (
    <div className="mb-4">
      <label className="block text-sm font-medium text-gray-700 mb-2">
        {label} {required && <span className="text-red-500">*</span>}
      </label>

      {/* 切换 URL / 文件上传 */}
      <div className="flex gap-2 mb-2">
        <button
          type="button"
          onClick={() => setInputMode('url')}
          className={`text-xs px-3 py-1.5 rounded-lg transition-colors ${
            inputMode === 'url' ? 'bg-indigo-100 text-indigo-700' : 'text-gray-500 hover:bg-gray-100'
          }`}
        >
          URL 地址
        </button>
        <button
          type="button"
          onClick={() => setInputMode('file')}
          className={`text-xs px-3 py-1.5 rounded-lg transition-colors ${
            inputMode === 'file' ? 'bg-indigo-100 text-indigo-700' : 'text-gray-500 hover:bg-gray-100'
          }`}
        >
          本地上传
        </button>
      </div>

      {/* URL 输入模式 */}
      {inputMode === 'url' && (
        <div className="space-y-2">
          <input
            type="text"
            value={isUrl ? value : ''}
            onChange={e => {
              setPreviewUrl(current => {
                if (current) URL.revokeObjectURL(current);
                return '';
              });
              onChange(e.target.value);
            }}
            placeholder="https://example.com/image.jpg"
            className="w-full px-4 py-2.5 border border-gray-200 rounded-lg focus:ring-2 focus:ring-indigo-500 focus:border-transparent outline-none"
          />
          {value && isUrl && (
            <div className="relative group">
              {/* 用户可能粘后端下发的 http(s) 绝对地址（含 /code/），统一改写成同源+前缀；外部 CDN 原样 */}
              <img src={mediaUrl(value)} alt="预览" className="max-h-48 rounded-lg border border-gray-200" />
              <button
                onClick={() => onChange('')}
                className="absolute top-2 right-2 p-1.5 bg-red-500 text-white rounded-lg opacity-0 group-hover:opacity-100 transition-opacity"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
          )}
        </div>
      )}

      {/* 文件上传模式 */}
      {inputMode === 'file' && (
        <>
          {value && !isUrl ? (
            <div className="relative group">
              {previewUrl ? (
                // 本地 blob 预览（URL.createObjectURL），不经部署前缀
                <img src={previewUrl} alt="上传的图片" className="max-h-48 rounded-lg border border-gray-200" />
              ) : (
                <div className="rounded-lg border border-gray-200 bg-gray-50 px-3 py-2 text-xs text-gray-500 break-all">
                  已上传：{value}
                </div>
              )}
              <button
                onClick={() => {
                  setPreviewUrl(current => {
                    if (current) URL.revokeObjectURL(current);
                    return '';
                  });
                  onChange('');
                }}
                className="absolute top-2 right-2 p-1.5 bg-red-500 text-white rounded-lg opacity-0 group-hover:opacity-100 transition-opacity"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
          ) : (
            <div
              onDragOver={handleDragOver}
              onDragLeave={handleDragLeave}
              onDrop={handleDrop}
              onClick={() => fileInputRef.current?.click()}
              className={`relative group border-2 border-dashed rounded-lg p-8 text-center cursor-pointer transition-colors ${
                isDragging ? 'border-indigo-500 bg-indigo-50' : 'border-gray-300 hover:border-gray-400'
              }`}
            >
              <input
                ref={fileInputRef}
                type="file"
                accept="image/*"
                onChange={handleFileSelect}
                className="hidden"
              />
              {uploading ? (
                <Loader2 className="w-8 h-8 mx-auto mb-2 text-indigo-500 animate-spin" />
              ) : (
                <Upload className="w-8 h-8 mx-auto mb-2 text-gray-400" />
              )}
              <p className="text-sm text-gray-500">
                拖拽图片到此处，或 <span className="text-indigo-600">点击选择文件</span>
              </p>
              <p className="text-xs text-gray-400 mt-1">支持 PNG、JPG、WebP 等格式</p>
              <ImageUploadSpecHint align="left" />
            </div>
          )}
        </>
      )}
      {uploadError && (
        <ImageUploadErrorDialog message={uploadError} onClose={() => setUploadError(null)} />
      )}
    </div>
  );
}

// 音频参考大小限制与视频参考 MIME（与沙盒后端约定一致）
const MAX_AUDIO_BYTES = 20 * 1024 * 1024;
const MAX_VIDEO_BYTES = 200 * 1024 * 1024;
const VIDEO_ACCEPT = '.mp4,.mov,.webm,video/mp4,video/quicktime,video/webm';

// 音频参考上传组件：URL 直填（HTTP(S)/data:）或本地上传（复用 /api/upload_media），
// 本地文件由后端转换为服务端可访问 URL
function AudioRefUploader({ value, onChange }: { value: string; onChange: (url: string) => void }) {
  const [isDragging, setIsDragging] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [inputMode, setInputMode] = useState<'url' | 'file'>(value && (value.startsWith('http') || value.startsWith('data:')) ? 'url' : 'file');
  const fileInputRef = useRef<HTMLInputElement>(null);

  const handleDragOver = (e: DragEvent) => { e.preventDefault(); setIsDragging(true); };
  const handleDragLeave = (e: DragEvent) => { e.preventDefault(); setIsDragging(false); };
  const handleDrop = async (e: DragEvent) => {
    e.preventDefault();
    setIsDragging(false);
    if (e.dataTransfer.files.length > 0) await uploadFile(e.dataTransfer.files[0]);
  };
  const handleFileSelect = async (e: React.ChangeEvent<HTMLInputElement>) => {
    if (e.target.files && e.target.files.length > 0) await uploadFile(e.target.files[0]);
  };
  const uploadFile = async (file: File) => {
    if (!file.type.startsWith('audio/')) {
      alert('请选择音频文件（mp3 / wav / m4a 等）');
      return;
    }
    if (file.size > MAX_AUDIO_BYTES) {
      alert('音频文件不能超过 20MB');
      return;
    }
    setUploading(true);
    try {
      const result = await uploadMedia(file);
      onChange(result.file_path);
    } catch (e) {
      alert(e instanceof Error ? e.message : '上传失败');
    } finally {
      setUploading(false);
    }
  };

  const isDirect = value.startsWith('http://') || value.startsWith('https://') || value.startsWith('data:');

  return (
    <div className="mb-4">
      <label className="block text-sm font-medium text-gray-700 mb-2">音频参考（唇形同步等，可选）</label>
      <div className="flex gap-2 mb-2">
        <button
          type="button"
          onClick={() => setInputMode('url')}
          className={`text-xs px-3 py-1.5 rounded-lg transition-colors ${
            inputMode === 'url' ? 'bg-indigo-100 text-indigo-700' : 'text-gray-500 hover:bg-gray-100'
          }`}
        >
          URL 地址
        </button>
        <button
          type="button"
          onClick={() => setInputMode('file')}
          className={`text-xs px-3 py-1.5 rounded-lg transition-colors ${
            inputMode === 'file' ? 'bg-indigo-100 text-indigo-700' : 'text-gray-500 hover:bg-gray-100'
          }`}
        >
          本地上传
        </button>
      </div>

      {inputMode === 'url' && (
        <div className="space-y-2">
          <input
            type="text"
            value={isDirect ? value : ''}
            onChange={e => onChange(e.target.value)}
            placeholder="https://example.com/audio.wav（或 data:audio/wav;base64,...）"
            className="w-full px-4 py-2.5 border border-gray-200 rounded-lg focus:ring-2 focus:ring-indigo-500 focus:border-transparent outline-none"
          />
          {value && isDirect && (
            <div className="relative group">
              {/* 同图片预览：站内 /code/ 绝对地址补前缀，外部地址与 data: 原样 */}
              <audio src={mediaUrl(value)} controls className="w-full" />
              <button
                onClick={() => onChange('')}
                className="absolute top-2 right-2 p-1.5 bg-red-500 text-white rounded-lg opacity-0 group-hover:opacity-100 transition-opacity"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
          )}
        </div>
      )}

      {inputMode === 'file' && (
        value && !isDirect ? (
          <div className="relative group rounded-lg border border-gray-200 bg-gray-50 px-3 py-2 text-xs text-gray-500 break-all">
            已上传：{value}
            <button
              onClick={() => onChange('')}
              className="absolute top-2 right-2 p-1.5 bg-red-500 text-white rounded-lg opacity-0 group-hover:opacity-100 transition-opacity"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        ) : (
          <div
            onDragOver={handleDragOver}
            onDragLeave={handleDragLeave}
            onDrop={handleDrop}
            onClick={() => fileInputRef.current?.click()}
            className={`border-2 border-dashed rounded-lg p-6 text-center cursor-pointer transition-colors ${
              isDragging ? 'border-indigo-500 bg-indigo-50' : 'border-gray-300 hover:border-gray-400'
            }`}
          >
            <input
              ref={fileInputRef}
              type="file"
              accept="audio/*"
              onChange={handleFileSelect}
              className="hidden"
            />
            {uploading ? (
              <Loader2 className="w-6 h-6 mx-auto mb-2 text-indigo-500 animate-spin" />
            ) : (
              <Upload className="w-6 h-6 mx-auto mb-2 text-gray-400" />
            )}
            <p className="text-sm text-gray-500">
              拖拽音频到此处，或 <span className="text-indigo-600">点击选择文件</span>
            </p>
            <p className="text-xs text-gray-400 mt-1">支持 mp3、wav、m4a 等，不超过 20MB</p>
          </div>
        )
      )}
    </div>
  );
}

// 参考视频上传组件：多选 mp4/mov/webm，上传后以文件路径列表提交（后端按 input_references 上传）
function VideoRefsUploader({ paths, onChange }: { paths: string[]; onChange: (paths: string[]) => void }) {
  const [uploading, setUploading] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const uploadFiles = async (files: FileList) => {
    const accepted: string[] = [];
    setUploading(true);
    try {
      for (const file of Array.from(files)) {
        const okType = file.type.startsWith('video/') || /\.(mp4|mov|webm)$/i.test(file.name);
        if (!okType) {
          alert(`不支持的文件类型：${file.name}（仅支持 mp4 / mov / webm）`);
          continue;
        }
        if (file.size > MAX_VIDEO_BYTES) {
          alert(`视频文件不能超过 200MB：${file.name}`);
          continue;
        }
        const result = await uploadMedia(file);
        accepted.push(result.file_path);
      }
      if (accepted.length) onChange([...paths, ...accepted]);
    } catch (e) {
      alert(e instanceof Error ? e.message : '上传失败');
    } finally {
      setUploading(false);
    }
  };

  return (
    <div className="mb-4">
      <label className="block text-sm font-medium text-gray-700 mb-2">参考视频（主体/背景迁移等，可选）</label>
      <div
        onClick={() => fileInputRef.current?.click()}
        className="border-2 border-dashed border-gray-300 hover:border-gray-400 rounded-lg p-5 text-center cursor-pointer transition-colors"
      >
        <input
          ref={fileInputRef}
          type="file"
          accept={VIDEO_ACCEPT}
          multiple
          onChange={e => {
            if (e.target.files && e.target.files.length > 0) uploadFiles(e.target.files);
            e.target.value = '';
          }}
          className="hidden"
        />
        {uploading ? (
          <Loader2 className="w-6 h-6 mx-auto mb-1 text-indigo-500 animate-spin" />
        ) : (
          <Upload className="w-6 h-6 mx-auto mb-1 text-gray-400" />
        )}
        <p className="text-sm text-gray-500">
          选择一个或多个视频文件 <span className="text-indigo-600">（可与图片参考组合）</span>
        </p>
        <p className="text-xs text-gray-400 mt-1">支持 mp4、mov、webm，单个不超过 200MB</p>
      </div>
      {paths.length > 0 && (
        <div className="mt-2 space-y-1.5">
          {paths.map((path, index) => (
            <div key={`${path}-${index}`} className="flex items-center justify-between rounded-lg border border-gray-200 bg-gray-50 px-3 py-2 text-xs text-gray-500">
              <span className="truncate">视频 {index + 1}：{path}</span>
              <button
                onClick={() => onChange(paths.filter((_, i) => i !== index))}
                className="ml-2 p-1 text-red-500 hover:bg-red-50 rounded"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export default function SandboxPage() {
  const [activeTool, setActiveTool] = useState<ToolType>('llm');
  const [modelGroups, setModelGroups] = useState<Record<ToolType, ProviderGroup[]>>(EMPTY_MODEL_GROUPS);
  const [prompt, setPrompt] = useState('');
  const [imageUrl, setImageUrl] = useState('');
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState<string | null>(null);
  const [currentOutput, setCurrentOutput] = useState<HistoryRecord['output'] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [errorDetail, setErrorDetail] = useState<unknown>(null);
  const [copied, setCopied] = useState(false);
  const [activeVideoJob, setActiveVideoJob] = useState<ActiveVideoJob | null>(null);
  const videoSubmissionRef = useRef<{ id: string; fingerprint: string } | null>(null);
  const activeToolRef = useRef(activeTool);
  const activeVideoJobRef = useRef<ActiveVideoJob | null>(null);
  const updateActiveVideoJob = (
    next: ActiveVideoJob | null | ((current: ActiveVideoJob | null) => ActiveVideoJob | null),
  ) => {
    const value = typeof next === 'function' ? next(activeVideoJobRef.current) : next;
    activeVideoJobRef.current = value;
    setActiveVideoJob(value);
  };
  const cancelFenceRef = useRef<VideoCancelFence | null>(null);
  const loadedDeepLinkRef = useRef<string | null>(null);
  const deepLinkToolRef = useRef<ToolType | null>(null);
  useEffect(() => {
    activeToolRef.current = activeTool;
  }, [activeTool]);

  // 历史记录状态
  const [history, setHistory] = useState<HistoryRecord[]>([]);
  const historyRef = useRef<HistoryRecord[]>([]);
  useEffect(() => {
    historyRef.current = history;
  }, [history]);
  const [manageMode, setManageMode] = useState(false);
  const [deleting, setDeleting] = useState<string | null>(null);
  const [selectedRecord, setSelectedRecord] = useState<HistoryRecord | null>(null);
  const searchParams = useSearchParams();

  const firstModelId = (groups: ProviderGroup[]) => {
    const models = flattenModels(groups);
    return models.find(model => model.default)?.id || models[0]?.id || '';
  };

  const [selectedModel, setSelectedModel] = useState('');
  const [videoDispatchMode, setVideoDispatchMode] = useState<'auto' | 'manual'>('auto');
  const [videoProfileId, setVideoProfileId] = useState('');
  const [videoPools, setVideoPools] = useState<VideoProfile[]>([]);
  const [videoRatio, setVideoRatio] = useState('16:9');
  const [videoResolution, setVideoResolution] = useState('768P');
  const [videoDuration, setVideoDuration] = useState(5);
  // 媒体参考输入：音频参考（URL/上传件路径）与参考视频路径列表
  const [audioRefUrl, setAudioRefUrl] = useState('');
  const [videoRefPaths, setVideoRefPaths] = useState<string[]>([]);
  // 能力过滤后的视频模型分组：附加音频/视频参考时仅保留声明对应能力的模型
  const [filteredVideoGroups, setFilteredVideoGroups] = useState<ProviderGroup[] | null>(null);

  const flattenModels = (groups: ProviderGroup[]): ModelOption[] => groups.flatMap(group => group.models);

  const getModels = () => {
    if (activeTool === 'video' && filteredVideoGroups) return flattenModels(filteredVideoGroups);
    return flattenModels(modelGroups[activeTool] || []);
  };

  // 获取历史记录
  const fetchHistory = async () => {
    try {
      const resp = await apiFetch('/api/sandbox/history');
      const data = await readJsonResponse(resp);
      if (data.success) {
        historyRef.current = data.records;
        setHistory(data.records);
      }
    } catch (e) {
      console.error('Failed to fetch history:', e);
    }
  };

  useEffect(() => {
    // 延后到微任务执行：fetchHistory 传递包含 setState 的函数调用，
    // effect 体内同步调用会触发级联渲染（react-hooks/set-state-in-effect）
    queueMicrotask(() => { fetchHistory(); });
  }, []);

  useEffect(() => {
    let cancelled = false;
    fetchSandboxTasks().then(tasks => {
      if (cancelled) return;
      const active = tasks.find(task => task.tool === 'video' && task.job_id);
      if (!active) return;
      updateActiveVideoJob(current => current || {
        job_id: active.job_id!, record_id: active.record_id || active.id,
        state: active.status,
      });
    }).catch(() => {});
    return () => { cancelled = true; };
  }, []);

  useEffect(() => {
    let cancelled = false;
    Promise.all([
      fetchModelGroupsByType('llm'),
      fetchModelGroupsByType('vlm'),
      fetchModelGroupsByType('t2i'),
      fetchModelGroupsByType('i2i'),
      fetchModelGroupsByType('video'),
    ])
      .then(([llm, vlm, t2i, i2i, video]) => {
        if (cancelled) return;
        const groups = { llm, vlm, t2i, i2i, video };
        setModelGroups(groups);
        setSelectedModel(current => current || firstModelId(groups[activeTool]));
      })
      .catch(() => {});
    return () => { cancelled = true; };
  }, []);

  // 入口过滤：附加音频参考 → audio_reference；附加参考视频 → video_reference；
  // 两者同时附加时按多能力 AND 交集过滤，未声明全部所需能力的模型不出现在列表（spec）。
  // 过滤条件变化且不再有必需能力时，渲染期即回到"未过滤"态（替代 effect 内同步 setState）
  const hasRequiredVideoAbilities = activeTool === 'video' && (Boolean(audioRefUrl) || videoRefPaths.length > 0);
  const [filterSyncKey, setFilterSyncKey] = useState({ activeTool, audioRefUrl, videoRefPaths });
  if (
    filterSyncKey.activeTool !== activeTool ||
    filterSyncKey.audioRefUrl !== audioRefUrl ||
    filterSyncKey.videoRefPaths !== videoRefPaths
  ) {
    setFilterSyncKey({ activeTool, audioRefUrl, videoRefPaths });
    if (!hasRequiredVideoAbilities) setFilteredVideoGroups(null);
  }

  useEffect(() => {
    let cancelled = false;
    const requiredAbilities = activeTool === 'video'
      ? [audioRefUrl ? 'audio_reference' : null, videoRefPaths.length > 0 ? 'video_reference' : null].filter(Boolean) as string[]
      : [];
    if (requiredAbilities.length === 0) return;
    fetchVideoModelGroupsByAbility(requiredAbilities.join(','))
      .then(groups => { if (!cancelled) setFilteredVideoGroups(groups); })
      .catch(() => { if (!cancelled) setFilteredVideoGroups(null); });
    return () => { cancelled = true; };
  }, [activeTool, audioRefUrl, videoRefPaths]);

  const applyRecord = (record: HistoryRecord) => {
    setSelectedRecord(record);
    activeToolRef.current = record.tool as ToolType;
    setActiveTool(record.tool as ToolType);
    setSelectedModel(record.model);
    setPrompt(record.input.prompt || '');
    setImageUrl(record.input.reference_image || record.input.images?.[0] || '');
    setVideoRatio(record.input.ratio || '16:9');
    setVideoResolution(record.input.resolution || '768P');
    setVideoDuration(Number(record.input.duration) || 5);
    setAudioRefUrl(record.input.audio_url || '');
    setVideoRefPaths(record.input.reference_videos || []);
    if (record.output?.response) {
      setResult(record.output.response);
    } else {
      setResult(null);
    }
    setCurrentOutput(record.output || null);
    setLoading(false);
    setError(null);
    setErrorDetail(null);
  };

  // 检查 URL 参数，自动加载历史记录
  useEffect(() => {
    const recordId = searchParams.get('record');
    if (recordId && history.length > 0) {
      const record = history.find(r => r.id === recordId);
      if (record) {
        // 延后到微任务执行：applyRecord 内含多个同步 setState（react-hooks/set-state-in-effect）。
        // cancelled 守卫：依赖连续变化时丢弃尚未执行的过期回填（与原同步版等价，
        // 原版在 effect 体内同步执行、不存在跨 effect 的过期窗口）
        let cancelled = false;
        queueMicrotask(() => { if (!cancelled) applyRecord(record); });
        return () => { cancelled = true; };
      }
    }
  }, [searchParams, history]);

  const deepLinkTaskId = searchParams.get('task');
  useEffect(() => {
    const taskId = deepLinkTaskId;
    if (!taskId) {
      loadedDeepLinkRef.current = null;
      deepLinkToolRef.current = null;
      return;
    }
    if (loadedDeepLinkRef.current === taskId) return;
    let cancelled = false;
    let loading = false;
    let terminalResolved = false;
    let managedVideo = false;
    const initialTool = activeToolRef.current;

    const markLoaded = () => {
      if (!cancelled) loadedDeepLinkRef.current = taskId;
    };

    const applyTaskInput = (task: SandboxTask) => {
      const tool = task.tool as ToolType;
      deepLinkToolRef.current = tool;
      activeToolRef.current = tool;
      setActiveTool(tool);
      setSelectedModel(task.model);
      setPrompt(task.input?.prompt || '');
      setImageUrl(task.input?.reference_image || task.input?.images?.[0] || '');
      setVideoRatio(String(task.input?.ratio || '16:9'));
      setVideoResolution(String(task.input?.resolution || '768P'));
      setVideoDuration(Number(task.input?.duration) || 5);
      setAudioRefUrl(task.input?.audio_url || '');
      setVideoRefPaths(task.input?.reference_videos || []);
      setCurrentOutput(null);
      setResult(null);
      setError(null);
      setErrorDetail(null);
    };

    const clearVideoTerminal = () => {
      updateActiveVideoJob(null);
      setLoading(false);
      videoSubmissionRef.current = null;
      sessionStorage.removeItem('vc:sandbox-video-submission');
      terminalResolved = true;
      void fetchHistory();
    };

    const loadTerminalVideo = async (task: SandboxTask) => {
      if (task.status === 'succeeded') {
        let applied = false;
        try {
          const response = await apiFetch(`/api/sandbox/history/${task.record_id || task.id}`);
          const detail = await readJsonResponse(response);
          if (cancelled || activeToolRef.current !== 'video') return false;
          if (detail.success) {
            setCurrentOutput(detail.record.output || null);
            setResult(detail.record.output?.response || null);
            setError(null);
            setErrorDetail(null);
          } else {
            setError(detail.error || '视频作业已完成，但历史详情加载失败');
            setErrorDetail(detail.detail || detail.error_detail || null);
          }
          applied = true;
        } catch (exc) {
          if (!cancelled && activeToolRef.current === 'video') {
            setError(exc instanceof Error ? exc.message : '视频作业已完成，但历史详情加载失败');
            setErrorDetail(null);
            applied = true;
          }
        } finally {
          if (!cancelled && activeToolRef.current === 'video') clearVideoTerminal();
        }
        return applied;
      }
      if (cancelled) return false;
      const detail = task.error_detail as { reason?: string; error_code?: string } | undefined;
      setError(detail?.reason || `视频作业已${task.status === 'cancelled' ? '取消' : '失败'}`);
      setErrorDetail(task.error_detail || null);
      clearVideoTerminal();
      return true;
    };

    const loadTask = async () => {
      if (loading || cancelled) return false;
      loading = true;
      try {
        const resolved = await resolveSandboxDeepLink({
          taskId,
          fetchTask: fetchSandboxTask,
          getHistory: () => historyRef.current,
          fetchTasks: fetchSandboxTasks,
        });
        if (cancelled || activeToolRef.current !== initialTool || !resolved) return false;
        if (resolved.kind === 'record') {
          applyRecord(resolved.record as HistoryRecord);
          markLoaded();
          return true;
        }
        const task = resolved.task as SandboxTask;
        applyTaskInput(task);
        if (task.tool === 'video') managedVideo = true;
        if (task.tool === 'video' && ['succeeded', 'failed', 'cancelled'].includes(task.status)) {
          const applied = await loadTerminalVideo(task);
          if (applied) markLoaded();
          return applied;
        }
        setLoading(true);
        if (task.job_id) {
          updateActiveVideoJob({
            job_id: task.job_id,
            record_id: task.record_id || task.id,
            state: task.status,
            dispatch_phase: task.dispatch_phase,
            error_detail: task.error_detail,
          });
        }
        markLoaded();
        return true;
      } finally {
        loading = false;
      }
    };

    void loadTask().catch(() => {});
    const timer = window.setInterval(() => {
      if (terminalResolved || managedVideo || activeToolRef.current !== deepLinkToolRef.current) return;
      void fetchHistory().then(() => loadTask()).catch(() => {});
    }, 3000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [deepLinkTaskId]);

  // 删除历史记录
  const deleteRecord = async (id: string) => {
    setDeleting(id);
    try {
      const resp = await apiFetch(`/api/sandbox/history/${id}`, { method: 'DELETE' });
      const data = await readJsonResponse(resp);
      if (data.success) {
        const nextHistory = history.filter(r => r.id !== id);
        historyRef.current = nextHistory;
        setHistory(nextHistory);
        if (selectedRecord?.id === id) {
          setSelectedRecord(null);
          setResult(null);
          setCurrentOutput(null);
        }
      }
    } catch (e) {
      console.error('Failed to delete:', e);
    } finally {
      setDeleting(null);
    }
  };

  // 工具切换时重置模型选择
  const handleToolChange = (tool: ToolType) => {
    activeToolRef.current = tool;
    setActiveTool(tool);
    setSelectedModel(firstModelId(modelGroups[tool]));
    setResult(null);
    setCurrentOutput(null);
    setError(null);
    setErrorDetail(null);
    setLoading(false);
    setImageUrl('');
    setAudioRefUrl('');
    setVideoRefPaths([]);
  };

  useEffect(() => {
    fetchVideoProfiles()
      .then(payload => setVideoPools(payload.profiles || []))
      .catch(() => setVideoPools([]));
  }, []);

  // 监听工具变化，确保模型选择同步：工具/模型组/当前选中变化即校正（渲染期完成，
  // 替代 effect 内同步 setState；触发面与原 effect 依赖 [activeTool, modelGroups,
  // selectedModel] 一致——含 selectedModel 才能把历史回填的失效模型纠回默认）
  const [modelSyncKey, setModelSyncKey] = useState({ activeTool, modelGroups, selectedModel });
  if (
    modelSyncKey.activeTool !== activeTool ||
    modelSyncKey.modelGroups !== modelGroups ||
    modelSyncKey.selectedModel !== selectedModel
  ) {
    setModelSyncKey({ activeTool, modelGroups, selectedModel });
    const models = getModels();
    // 只有当前模型不在新工具的模型列表中时才更新
    if (!models.some(m => m.id === selectedModel)) {
      setSelectedModel(models.find(m => m.default)?.id || models[0]?.id || '');
    }
  }

  // 检查是否可以提交
  const canSubmit = () => {
    if (activeTool === 'video' && activeVideoJob) return false;
    if (activeTool === 'video' ? (videoDispatchMode === 'manual' && !selectedModel) : !selectedModel) return false;
    if (!prompt.trim() && activeTool !== 't2i') return false;
    if ((activeTool === 'i2i') && !imageUrl) return false;
    return true;
  };

  const handleSubmit = async () => {
    if (!canSubmit()) return;

    setLoading(true);
    setResult(null);
    setCurrentOutput(null);
    setError(null);
    setErrorDetail(null);

    try {
      let apiUrl = '';
      const body: Record<string, unknown> = {
        model: selectedModel,
        prompt: prompt,
      };
      if (activeTool === 'video') {
        body.video_dispatch_mode = videoDispatchMode;
        if (videoProfileId) body.video_profile_id = videoProfileId;
        if (videoDispatchMode === 'auto') {
          body.async_job = true;
          const fingerprint = JSON.stringify({
            prompt, image: imageUrl, audio: audioRefUrl, videos: videoRefPaths,
            ratio: videoRatio, resolution: videoResolution, duration: videoDuration,
            profile: videoProfileId, mode: videoDispatchMode,
          });
          let stored: { id: string; fingerprint: string } | null = null;
          try { stored = JSON.parse(sessionStorage.getItem('vc:sandbox-video-submission') || 'null'); } catch { stored = null; }
          const current = videoSubmissionRef.current || stored;
          const submissionId = current?.fingerprint === fingerprint
            ? current.id
            : (globalThis.crypto?.randomUUID?.() || `sub-${Date.now()}-${Math.random().toString(16).slice(2)}`);
          videoSubmissionRef.current = { id: submissionId, fingerprint };
          sessionStorage.setItem('vc:sandbox-video-submission', JSON.stringify(videoSubmissionRef.current));
          body.client_submission_id = submissionId;
        }
      }

      switch (activeTool) {
        case 'llm':
          apiUrl = '/api/sandbox/llm';
          break;
        case 'vlm':
          apiUrl = '/api/sandbox/vlm';
          body.images = [imageUrl];
          break;
        case 't2i':
          apiUrl = '/api/sandbox/t2i';
          break;
        case 'i2i':
          apiUrl = '/api/sandbox/i2i';
          body.image = imageUrl;
          break;
        case 'video':
          // Video generation can run long enough for the Next.js rewrite proxy to abort
          // while the FastAPI job still finishes. Call the API server directly.
          apiUrl = `${DIRECT_API_BASE}/api/sandbox/video`;
          body.image = imageUrl;
          body.ratio = videoRatio;
          body.resolution = videoResolution;
          body.duration = videoDuration;
          if (audioRefUrl) body.audio_url = audioRefUrl;
          if (videoRefPaths.length > 0) body.reference_videos = videoRefPaths;
          break;
      }

      const response = await apiFetch(apiUrl, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });

      const data = await readJsonResponse(response);

      if (activeTool === 'video' && response.status === 202 && data.job_id) {
        updateActiveVideoJob({
          job_id: data.job_id,
          record_id: data.record_id,
          submission_id: data.submission_id,
          state: data.dispatch?.state || 'queued',
        });
        setLoading(false);
        return;
      }

      if (data.success) {
        if (activeTool === 't2i' || activeTool === 'i2i' || activeTool === 'video') {
          const output = activeTool === 'video'
            ? { video_path: data.video_path }
            : { images: Array.isArray(data.result) ? data.result : [] };
          setCurrentOutput(output);
          setResult(null);
        } else {
          const output = { response: data.result };
          setCurrentOutput(output);
          setResult(data.result);
        }
        fetchHistory();
      } else {
        setError(data.error || data.detail?.reason || '未知错误');
        setErrorDetail(data.detail || data.error_detail || null);
      }
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : '请求失败');
      setErrorDetail(null);
    } finally {
      setLoading(false);
    }
  };

  const pollingJobId = activeVideoJob?.job_id;
  const pollingRecordId = activeVideoJob?.record_id;
  useEffect(() => {
    if (!pollingJobId || activeTool !== 'video') return;
    let cancelled = false;
    const coordinator = new VideoPollCoordinator();
    const clearTerminal = () => {
      updateActiveVideoJob(null);
      setLoading(false);
      videoSubmissionRef.current = null;
      sessionStorage.removeItem('vc:sandbox-video-submission');
      void fetchHistory();
    };
    const poll = async () => {
      const ticket = coordinator.begin();
      if (ticket === null) return;
      try {
        const job: VideoJobView = await fetchVideoJob(pollingJobId);
        if (cancelled || !coordinator.isCurrent(ticket)) return;
        updateActiveVideoJob(current => current ? {
          ...current, state: job.state, dispatch_phase: job.dispatch_phase,
          record_id: job.record_id || current.record_id, error_detail: job.error_detail,
        } : null);
        if (job.state === 'succeeded') {
          window.clearInterval(timer);
          try {
            const response = await apiFetch(`/api/sandbox/history/${job.record_id || pollingRecordId}`);
            const detail = await readJsonResponse(response);
            if (cancelled || !coordinator.isCurrent(ticket)) return;
            if (detail.success) {
              setCurrentOutput(detail.record.output || null);
              setResult(detail.record.output?.response || null);
              setError(null);
              setErrorDetail(null);
            } else {
              setError(detail.error || '视频作业已完成，但历史详情加载失败');
              setErrorDetail(detail.detail || detail.error_detail || null);
            }
          } catch (exc) {
            if (!cancelled && coordinator.isCurrent(ticket)) {
              setError(exc instanceof Error ? exc.message : '视频作业已完成，但历史详情加载失败');
              setErrorDetail(null);
            }
          } finally {
            if (!cancelled && coordinator.isCurrent(ticket)) clearTerminal();
          }
          coordinator.finish(ticket, true);
          return;
        }
        if (job.state === 'failed' || job.state === 'cancelled') {
          window.clearInterval(timer);
          const detail = job.error_detail as { reason?: string; error_code?: string } | undefined;
          setError(detail?.reason || `视频作业已${job.state === 'cancelled' ? '取消' : '失败'}`);
          setErrorDetail(job.error_detail || null);
          clearTerminal();
          coordinator.finish(ticket, true);
          return;
        }
        coordinator.finish(ticket, false);
      } catch (exc) {
        if (!cancelled && coordinator.isCurrent(ticket)) {
          coordinator.finish(ticket, false);
          console.error('Failed to poll video job:', exc);
        }
      }
    };
    void poll();
    const timer = window.setInterval(() => void poll(), 2000);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, [pollingJobId, pollingRecordId, activeTool]);

  const cancelVideoJob = async () => {
    const jobId = activeVideoJobRef.current?.job_id;
    if (!jobId) return;
    if (!cancelFenceRef.current) {
      cancelFenceRef.current = new VideoCancelFence(() => ({
        tool: activeToolRef.current,
        jobId: activeVideoJobRef.current?.job_id || null,
      }));
    }
    const ticket = cancelFenceRef.current.begin(jobId);
    try {
      const response = await apiFetch(`/api/video/jobs/${jobId}/cancel`, { method: 'POST' });
      const data = await readJsonResponse(response);
      if (!response.ok) throw new Error(data.error || data.detail?.reason || '取消失败');
      if (!cancelFenceRef.current?.isCurrent(ticket)) return;
      updateActiveVideoJob(current => current && current.job_id === jobId
        ? { ...current, state: data.state || 'reconciling' }
        : current);
    } catch (e) {
      if (!cancelFenceRef.current?.isCurrent(ticket)) return;
      setError(e instanceof Error ? e.message : '取消失败');
      setErrorDetail(null);
    }
  };

  const copyResult = async () => {
    const copyText = result || JSON.stringify(currentOutput, null, 2);
    if (!copyText) return;
    let ok = false;
    try {
      // navigator.clipboard 只在安全上下文（https/localhost）存在；http 内网部署
      // （含 Chrome 108）取不到。即使存在，也可能被权限拒（NotAllowedError）。
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(copyText);
        ok = true;
      }
    } catch {
      ok = false; // 落到下方的 execCommand 兜底
    }
    if (!ok) ok = copyWithExecCommand(copyText);
    setCopied(ok);
    if (ok) setTimeout(() => setCopied(false), 2000);
  };

  // 获取工具名称
  const getToolName = (tool: string) => {
    const t = tools.find(x => x.id === tool);
    return t?.name || tool;
  };

  // 格式化日期
  const formatDate = (dateStr: string) => {
    const date = new Date(dateStr);
    return date.toLocaleString('zh-CN', {
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
    });
  };

  // 获取图片输入的标签
  const getImageLabel = () => {
    switch (activeTool) {
      case 'vlm': return '上传图片';
      case 'i2i': return '参考图片';
      case 'video': return '首帧图片';
      default: return '图片';
    }
  };

  return (
    <div className="min-h-screen bg-gray-50/50">
      <BrandHeader />

      <main className="max-w-5xl mx-auto px-6 py-8">
        <>
            <div className="mb-8 text-center">
              <div className="inline-flex items-center gap-2 mb-3">
                <Hexagon className="w-7 h-7 text-blue-500" />
                <h1 className="text-2xl font-bold text-gray-800">临时工作台</h1>
              </div>
              <p className="text-sm text-gray-500">独立调用各种 AI 工具</p>
            </div>

            {/* 工具选择 */}
            <div className="grid grid-cols-5 gap-3 mb-8">
              {tools.map(tool => (
                <button
                  key={tool.id}
                  onClick={() => handleToolChange(tool.id)}
                  className={`p-4 rounded-xl border-2 transition-all text-center ${
                    activeTool === tool.id
                      ? 'border-indigo-500 bg-indigo-50 text-indigo-700 shadow-md'
                      : 'border-gray-200 bg-white text-gray-600 hover:border-gray-300 hover:shadow-sm'
                  }`}
                >
                  <div className="flex justify-center mb-2">{tool.icon}</div>
                  <div className="font-medium text-sm">{tool.name}</div>
                  <div className="text-xs text-gray-400">{tool.description}</div>
                </button>
              ))}
            </div>

            {/* 输入区域 */}
            <div className="bg-white rounded-2xl shadow-sm border border-gray-200 p-6 mb-6">
              {/* 模型选择 */}
              {activeTool === 'video' && (
                <div className="mb-4 rounded-xl bg-gray-50 p-3">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-medium text-gray-600">视频调度</span>
                    <div className="inline-flex rounded-lg bg-white p-0.5">
                      <button onClick={() => setVideoDispatchMode('auto')} className={`px-2 py-0.5 rounded text-[11px] ${videoDispatchMode === 'auto' ? 'bg-indigo-50 text-indigo-600' : 'text-gray-500'}`}>自动</button>
                      <button onClick={() => setVideoDispatchMode('manual')} className={`px-2 py-0.5 rounded text-[11px] ${videoDispatchMode === 'manual' ? 'bg-indigo-50 text-indigo-600' : 'text-gray-500'}`}>手动</button>
                    </div>
                  </div>
                  {videoDispatchMode === 'auto' ? (
                    <div className="mt-2 space-y-1">
                      <select value={videoProfileId} onChange={e => setVideoProfileId(e.target.value)} className="w-full rounded-lg border border-gray-200 bg-white px-3 py-2 text-xs text-gray-700">
                        <option value="">后端默认推荐</option>
                        {videoPools.map(pool => (
                          <option key={pool.id} value={pool.id} disabled={pool.state === 'not_ready'}>{pool.name || pool.id} · {pool.state}</option>
                        ))}
                      </select>
                      <p className="text-[10px] text-gray-400">自动模式按资源池排队；t2va 无池时请切到手动并选择模型。</p>
                    </div>
                  ) : null}
                </div>
              )}
              {(activeTool !== 'video' || videoDispatchMode === 'manual') && (
              <div className="mb-4">
                <div className="flex items-center justify-between">
                  <div className="flex-1">
                    <label className="block text-sm font-medium text-gray-700 mb-2">选择模型</label>
                    <select
                      value={selectedModel}
                      onChange={e => setSelectedModel(e.target.value)}
                      className="w-full px-4 py-2.5 border border-gray-200 rounded-lg focus:ring-2 focus:ring-indigo-500 focus:border-transparent outline-none"
                    >
                      {getModels().map(m => (
                        <option key={m.id} value={m.id}>{m.label}</option>
                      ))}
                    </select>
                  </div>
                </div>
              </div>
              )}

              {activeTool === 'video' && (
                <div className="mb-4 grid grid-cols-1 gap-3 md:grid-cols-3">
                  <label className="block">
                    <span className="mb-1.5 block text-xs font-medium text-gray-500">分辨率</span>
                    <select
                      value={videoResolution}
                      onChange={e => setVideoResolution(e.target.value)}
                      className="h-10 w-full rounded-lg border border-gray-200 bg-white px-3 text-sm text-gray-700 outline-none focus:border-transparent focus:ring-2 focus:ring-indigo-500"
                    >
                      {VIDEO_RESOLUTIONS.map(item => (
                        <option key={item.id} value={item.id}>{item.label}</option>
                      ))}
                    </select>
                  </label>
                  <label className="block">
                    <span className="mb-1.5 block text-xs font-medium text-gray-500">长宽比</span>
                    <select
                      value={videoRatio}
                      onChange={e => setVideoRatio(e.target.value)}
                      className="h-10 w-full rounded-lg border border-gray-200 bg-white px-3 text-sm text-gray-700 outline-none focus:border-transparent focus:ring-2 focus:ring-indigo-500"
                    >
                      {VIDEO_RATIOS.map(item => (
                        <option key={item.id} value={item.id}>{item.label}</option>
                      ))}
                    </select>
                  </label>
                  <label className="block">
                    <span className="mb-1.5 block text-xs font-medium text-gray-500">时长</span>
                    <select
                      value={videoDuration}
                      onChange={e => setVideoDuration(Number(e.target.value))}
                      className="h-10 w-full rounded-lg border border-gray-200 bg-white px-3 text-sm text-gray-700 outline-none focus:border-transparent focus:ring-2 focus:ring-indigo-500"
                    >
                      {VIDEO_DURATIONS.map(item => (
                        <option key={item.id} value={item.id}>{item.label}</option>
                      ))}
                    </select>
                  </label>
                </div>
              )}

              {/* 图片上传（部分工具需要） */}
              {(activeTool === 'vlm' || activeTool === 'i2i' || activeTool === 'video') && (
                <ImageUploader
                  value={imageUrl}
                  onChange={setImageUrl}
                  required={activeTool === 'i2i'}
                  label={getImageLabel()}
                />
              )}

              {/* 媒体参考上传（视频生成）：音频参考与参考视频，与图片参考并列 */}
              {activeTool === 'video' && (
                <>
                  <AudioRefUploader value={audioRefUrl} onChange={setAudioRefUrl} />
                  <VideoRefsUploader paths={videoRefPaths} onChange={setVideoRefPaths} />
                </>
              )}

              {/* 提示词输入 */}
              <div className="mb-4">
                <label className="block text-sm font-medium text-gray-700 mb-2">
                  {activeTool === 'llm' ? '对话内容' :
                   activeTool === 'vlm' ? '想了解图片的什么问题？' :
                   activeTool === 't2i' ? '图片描述（英文效果更好）' :
                   activeTool === 'i2i' ? '希望生成什么样的图片？' :
                   '视频描述（希望生成什么样的视频？）'}
                </label>
                <textarea
                  value={prompt}
                  onChange={e => setPrompt(e.target.value)}
                  placeholder={
                    activeTool === 'llm' ? '输入你想问的问题...' :
                    activeTool === 'vlm' ? '描述这张图片的内容...' :
                    'A cute cat sitting on a couch, realistic style'
                  }
                  rows={4}
                  className="w-full px-4 py-3 border border-gray-200 rounded-lg focus:ring-2 focus:ring-indigo-500 focus:border-transparent outline-none resize-none"
                />
              </div>

              {activeTool === 'video' && activeVideoJob && (
                <div className="mb-4 rounded-xl border border-indigo-100 bg-indigo-50 p-3 text-xs text-indigo-700">
                  <div className="flex items-center justify-between gap-3">
                    <div>
                      <p className="font-medium">受管视频作业：{activeVideoJob.state}</p>
                      <p className="mt-1 break-all text-[10px] text-indigo-500">job {activeVideoJob.job_id} · record {activeVideoJob.record_id}</p>
                    </div>
                    <button
                      type="button"
                      onClick={() => void cancelVideoJob()}
                      disabled={activeVideoJob.state === 'cancelled'}
                      className="rounded-lg bg-white px-3 py-1.5 text-[11px] text-indigo-600 disabled:opacity-50"
                    >
                      停止
                    </button>
                  </div>
                </div>
              )}

              {/* 提交按钮 */}
              <button
                onClick={handleSubmit}
                disabled={loading || !canSubmit()}
                className="w-full py-3 px-6 bg-indigo-600 text-white font-medium rounded-xl hover:bg-indigo-700 disabled:opacity-50 disabled:cursor-not-allowed transition-colors flex items-center justify-center gap-2"
              >
                {loading ? (
                  <>
                    <Loader2 className="w-5 h-5 animate-spin" />
                    <span>处理中...</span>
                  </>
                ) : (
                  <>
                    <Sparkles className="w-5 h-5" />
                    <span>生成</span>
                  </>
                )}
              </button>
            </div>

            {/* 结果展示 */}
            {(currentOutput || error) && (
              <div className={`rounded-2xl border p-6 ${error ? 'bg-red-50 border-red-200' : 'bg-green-50 border-green-200'}`}>
                <div className="flex items-center justify-between mb-3">
                  <h3 className={`font-medium ${error ? 'text-red-700' : 'text-green-700'}`}>
                    {error ? '错误' : '结果'}
                  </h3>
                  {!error && currentOutput && (
                    <button onClick={copyResult} className="p-2 rounded-lg hover:bg-white/50 transition-colors" title="复制结果">
                      {copied ? <Check className="w-4 h-4 text-green-600" /> : <Copy className="w-4 h-4 text-gray-500" />}
                    </button>
                  )}
                </div>
                {error ? (
                  <div className="space-y-2">
                    <p className="text-red-600 text-sm">{error}</p>
                    {errorDetail != null && (
                      <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-white/70 p-2 text-[10px] text-red-500">{JSON.stringify(errorDetail, null, 2)}</pre>
                    )}
                  </div>
                ) : (
                  <SandboxOutput output={currentOutput} />
                )}
              </div>
            )}
          <section className="mt-10">
            <div className="flex items-center gap-2 mb-4">
              <FolderOpen className="w-4 h-4 text-gray-400" />
              <h2 className="text-sm font-medium text-gray-600">{getToolName(activeTool)}历史记录</h2>
              <button
                onClick={() => setManageMode(value => !value)}
                className={`ml-auto text-xs px-2.5 h-8 rounded-lg transition-colors ${
                  manageMode ? 'bg-red-50 text-red-600 hover:bg-red-100' : 'bg-gray-100 text-gray-500 hover:bg-gray-200'
                }`}
              >
                {manageMode ? '完成' : '管理'}
              </button>
            </div>
            {history.filter(record => record.tool === activeTool).length === 0 ? (
              <div className="h-32 rounded-xl border border-dashed border-gray-200 bg-white/70 flex items-center justify-center text-sm text-gray-400">
                暂无历史记录
              </div>
            ) : (
              <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                {history.filter(record => record.tool === activeTool).map(record => (
                  <div
                    key={record.id}
                    onClick={() => {
                      if (manageMode) return;
                      setSelectedRecord(record);
                      setPrompt(record.input.prompt || '');
                      setImageUrl(record.input.reference_image || record.input.images?.[0] || '');
                      setCurrentOutput(record.output || null);
                      setResult(record.output?.response || null);
                      setError(null);
                    }}
                    className={`bg-white rounded-xl border border-gray-200 p-4 hover:border-indigo-300 hover:shadow-sm transition-all ${manageMode ? '' : 'cursor-pointer'}`}
                  >
                    <div className="flex items-start justify-between gap-3">
                      <div className="min-w-0">
                        <div className="text-sm font-medium text-gray-700 truncate">
                          {record.input.prompt || record.input.reference_image || '(无提示词)'}
                        </div>
                        <div className="mt-1.5 flex flex-wrap items-center gap-2">
                          <span className="text-[10px] bg-indigo-50 text-indigo-600 px-1.5 py-0.5 rounded">{record.model}</span>
                          <span className="text-[10px] text-gray-400">{formatDate(record.created_at)}</span>
                        </div>
                      </div>
                      {manageMode && (
                        <button
                          onClick={event => {
                            event.stopPropagation();
                            deleteRecord(record.id);
                          }}
                          disabled={deleting === record.id}
                          className="w-8 h-8 rounded-lg text-red-500 bg-red-50 hover:bg-red-100 flex items-center justify-center flex-shrink-0"
                        >
                          {deleting === record.id ? <Loader2 className="w-4 h-4 animate-spin" /> : <Trash2 className="w-4 h-4" />}
                        </button>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </section>
        </>
      </main>
    </div>
  );
}
