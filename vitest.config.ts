import { resolve } from 'node:path'
import { defineConfig } from 'vitest/config'

// 前端单测均为纯 TS 逻辑（无 DOM 依赖），统一 node 环境。
export default defineConfig({
  // 与 electron.vite.config.ts 的 renderer alias 保持一致，测试里才能按 '@/…' 导入
  resolve: {
    alias: { '@': resolve(__dirname, 'frontend') },
  },
  test: {
    // electron/** 也在范围内：数据面会话（gateway-transport）依赖 node:stream/tls，
    // 搬不进 shared/（那边同时被 tsconfig.web 收，而 web 侧没有 node 类型）。
    // 放在代码旁边、由 tsconfig.node 检查，是它唯一能被测到的位置。
    // shared/** 必须显式列出：include 是白名单而非「全仓默认」，gateway-mux.test.ts
    // 从 frontend/utils 迁到 shared/ 后曾落在白名单外，整组帧层守卫静默脱管。
    include: ['frontend/**/*.{test,spec}.ts', 'electron/**/*.{test,spec}.ts', 'shared/**/*.{test,spec}.ts'],
    environment: 'node',
    globals: false,
    // 默认所有 .css 都被替换成空模块 —— variables.test.ts 用 ?raw 读令牌表与
    // 消费方，空模块会让它"找不到主题块"（或更坏：断言悄悄通过）而不是读到源码。
    // 放行 global.css：::selection 那条消费方在它里面，令牌表与它的读取方必须在
    // 同一份断言里对得上，否则 --wash 又是一个只写不读的令牌。
    // 其余三份同理，且它们是被"全仓扫"类守卫扫的对象：漏一份 = 那条守卫对那个文件
    // 恒真（approval-card.css 曾因此带着 14 处 var() 回落值躲过裸引用守卫，
    // 而回落值 #38bdf8/#ef4444 早已和 :root 的 #9cdcfe/#ff6b6b 漂移）。
    css: {
      include: [
        /variables\.css/,
        /global\.css/,
        /approval-card\.css/,
        /settings-groups\.css/,
        /settings-panel-base\.css/,
        // 清单面板共享样式：variables.test.ts 按目录前缀扫设置族，放行才能读到真内容
        /settings-list\.css/,
        /button\.css/,
        // Docker 页的样式守卫（DockerView.guards.test.ts 断言「共享原子全收在 .docker-view 下」）
        /docker-page\.css/,
        // K8s 页同理：没放行的话 .k8s-view 的原子守卫会对着空模块恒真
        /k8s-page\.css/,
        // 24 栅格规范：spec-tokens 的令牌与消费方断言
        // （spec-button.css 曾与 button.css 平行，已删除——它的断言并入 button.css；
        //   grid.css 亦已退役，栅格令牌收在 spec-tokens.css 内）
        /spec-tokens\.css/,
        // 批次3：SFC 内联 <style> 外提为同目录 .css。这些规则原先在 .vue 里被 ?raw
        // 读到，外提后必须一并放行，否则「令牌消费方 / 空串」类守卫会静默失效。
        /(?:dashboard-view(?:-global)?|git-repo-detail-panel|models-panel|git-accel-panel|git-repos-panel|gpu-nvtop-panel|ssh-view|connection-modal)\.css/,
        // 知识图谱视图样式（KnowledgeGraph.guards.test.ts 的线型/透明度断言打在它上）
        /knowledge-graph-view\.css/,
        // 知识图谱页壳层样式（单页三栏的强调脊 / 无颜色字面量守卫打在它上）
        /knowledge-graph-page\.css/,
        // 星图视图样式同理：外圈/内芯/胶囊/四种线型的断言打在它上，不放行就是空模块恒真
        /knowledge-star-graph\.css/,
        // 星河视图样式：variables.test.ts 全仓扫需要读到真实内容
        /knowledge-galaxy\.css/,
        // 层级组收尾档（同心圆）：角色色别名的断言打在它上，
        // 且这份 CSS 进 KnowledgeGraph.guards.test.ts 的全量扫对象，漏放行 = 对空模块恒真
        /knowledge-concentric\.css/,
        // 稿纸书写面样式：--kb-row 的真实消费方在它里面；不放行的话「每条令牌都有
        // 消费方」这条守卫对它是空模块恒真，画布下线后就直接报错
        /knowledge-blocks\.css/,
        // 轨迹工作台样式外提：全仓扫令牌消费方的守卫必须读到真实内容
        /trace-workbench\.css/,
      ],
    },
  },
})
