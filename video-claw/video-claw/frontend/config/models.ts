/* ─── Provider + Model 分组结构 ─── */
export interface ModelOption {
    id: string;
    label: string;
    default?: boolean;
}

export interface ProviderGroup {
    provider: string;
    label: string;
    models: ModelOption[];
}

export type VideoGenerationMode = 'first_frame' | 'start_end_frame' | 'reference';

export const VIDEO_GENERATION_MODES: Array<{ id: VideoGenerationMode; label: string; ability: string; modelKey: string; disabled?: boolean }> = [
    { id: 'first_frame', label: '首帧生视频（该功能暂未开发，敬请期待）', ability: 'first_frame_i2v', modelKey: 'video_first_frame_model', disabled: true },
    { id: 'start_end_frame', label: '首尾帧生视频（该功能暂未开发，敬请期待）', ability: 'start_end_frame_i2v', modelKey: 'video_start_end_model', disabled: true },
    { id: 'reference', label: '参考图生视频', ability: 'reference_to_video', modelKey: 'video_reference_model' },
];

export function videoModeAbility(mode: string | undefined) {
    return VIDEO_GENERATION_MODES.find(item => item.id === mode)?.ability || 'first_frame_i2v';
}

export function videoModeModelKey(mode: string | undefined) {
    return VIDEO_GENERATION_MODES.find(item => item.id === mode)?.modelKey || 'video_first_frame_model';
}

export const STYLES = [
    { id: 'comic-book', label: 'Comic Book / 漫画' },
    { id: 'anime', label: 'Anime / 动漫' },
    { id: 'realistic', label: 'Realistic / 写实' },
    { id: '3d-disney', label: '3D Disney / 迪士尼' },
    { id: 'watercolor', label: 'Watercolor / 水彩' },
    { id: 'oil-painting', label: 'Oil Painting / 油画' },
    { id: 'cyberpunk', label: 'Cyberpunk / 赛博朋克' },
    { id: 'chinese-ink', label: 'Chinese Ink / 水墨' },
];

/* ─── 视频比例 ─── */
// 适配 Pika-H3-Flex 模型：使用文档声明的 11 种画幅（原生 480p/768p）。
export const VIDEO_RATIOS = [
    { id: '21:9', label: '21:9', ratio: '21:9' },
    { id: '16:9', label: '16:9', ratio: '16:9' },
    { id: '3:2', label: '3:2', ratio: '3:2' },
    { id: '4:3', label: '4:3', ratio: '4:3' },
    { id: '5:4', label: '5:4', ratio: '5:4' },
    { id: '1:1', label: '1:1', ratio: '1:1' },
    { id: '4:5', label: '4:5', ratio: '4:5' },
    { id: '3:4', label: '3:4', ratio: '3:4' },
    { id: '2:3', label: '2:3', ratio: '2:3' },
    { id: '9:16', label: '9:16', ratio: '9:16' },
    { id: '9:21', label: '9:21', ratio: '9:21' },
];

/* ─── 视频分辨率 ─── */
// 适配 Pika-H3-Flex 模型：严格对照文档，仅保留原生 480P/768P。
export const VIDEO_RESOLUTIONS = [
    { id: '480P', label: '480P' },
    { id: '768P', label: '768P（默认短边 768）' },
];

/* ─── 视频模型能力（/api/models capabilities 下发；未声明维度按全量选项处理） ─── */
export interface VideoModelCapabilities {
    duration?: { min?: number; max?: number };
    fps?: number[];
    ratios?: string[];
    resolutions?: string[];
    short_edge?: number;
}

/**
 * 图像模型能力声明（openspec: custom-image-adapter-fidelity）。
 * 字段由后端按合法范围过滤后下发，前端只用于展示与发送前提示，不自行推断默认值。
 */
export interface ImageModelCapabilities {
    max_reference_images?: number;
    num_inference_steps?: number;
    true_cfg_scale?: number;
    seed?: number;
    size_alignment?: number;
    turbo?: boolean;
}
