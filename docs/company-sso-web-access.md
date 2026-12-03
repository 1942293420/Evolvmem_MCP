# EvolvMem Web 的总控台登录边界

本次只接入 Web。总控台 SSO 配置默认关闭；未开启时保留原独立飞书登录。本次不改变 MCP 接入、后台整理、AI 开关、记忆归属、内部管理员角色或原知识库授权。

```mermaid
flowchart LR
    A[打开当前页面] --> B[总控台飞书登录]
    B --> C{当前用户获准进入 EvolvMem?}
    C -->|否| D[拒绝进入并隐藏资料]
    C -->|是| E{现有 EvolvMem 内部账号可用?}
    E -->|待分配| F[展示自助注册申请表单]
    F --> F2[提交申请并通知管理员]
    F2 --> F3{管理员一键审批?}
    F3 -->|通过| F4[自动建号 + 建独立历史库]
    F4 --> H
    F3 -->|拒绝| F
    E -->|停用| G[显示内部账号已停用]
    E -->|可用| H[按原角色与知识库授权读取]
    H --> I[回到原页面和筛选]
```

总控台决定能否进入；EvolvMem 继续决定当前用户能看和管理哪些知识库。中央管理员资格不转换为 EvolvMem 管理员。`/auth/ops/status` 的 `can_write` 保留旧版 owner 语义，不用于覆盖 v2 的原账号、库和业务权限。

```mermaid
sequenceDiagram
    participant B as 浏览器
    participant E as EvolvMem Web
    participant C as 总控台
    participant N as EvolvMem 原权限
    B->>E: /auth/login?next=本地原路径
    E->>C: 发起统一登录并携带安全返回路径
    C-->>B: 设置共享父会话并回到目标页面
    B->>E: 携带共享父会话打开原页面
    E->>C: 通过固定 loopback 核对父会话与进入资格
    E->>N: 匹配原内部账号和启停状态
    alt 内部账号待分配 (native_status=pending)
        E-->>B: 返回 pending 状态与注册申请表单（无业务载荷）
        B->>E: POST /auth/registration-request (附带 Origin + CSRF)
        E->>N: 写入 em_control.registration_requests 并异步通知管理员
        Note over B,E: 待审批期间继续拦截 /api/* 业务接口 (403 account_pending)
        Note over E,N: 管理员在「权限与底座」点击通过 → 自动建号 + 建独立 PG 历史库 + 授权
        B->>E: 5 秒状态轮询 /api/auth/me 或 /auth/ops/status
        E-->>B: native_status=ready → 自动进入工作台
    else 内部账号可用
        E-->>B: 返回页面，保留原 path/query/hash
        B->>E: 读取原业务 API
        E->>C: 通过固定 loopback 逐请求核对父会话与进入资格
        E->>N: 执行原库、项目和业务权限检查
        N-->>B: 仅返回已授权资料
    end
    B->>E: 退出，附带 CSRF 校验
    E->>C: 撤销中央父会话
    E-->>B: 隐藏资料，保留手动登录入口
```

浏览器先从 `/api/auth/me` 读取 `central_sso: true` 标记，确认启用后才使用总控台状态接口。每 5 秒以及窗口重新获得焦点时核对身份。401、403、503 或身份变化会隐藏业务资料、关闭详情和编辑窗口，并使晚到请求失效；不会通过演示资料绕过授权。

同一用户的筛选与未保存草稿按不透明身份作用域保留；各知识库分别保存浏览状态。重新登录后，只有确认相同身份及该知识库仍可访问、可管理时才恢复相关内容。切换身份和知识库先清空旧业务载荷。浏览器缓存不替代服务端访问检查。

默认 v2 首页“登录与知识库访问”展示相同的三层边界。原理入口继续使用现有页面路由，不改变产品导航与整理流程。

## 验证范围

本次隔离验证通过 89 项 Python 测试（统一准入、原 Web/auth 和公开源码导出）、19 项前端 Node 测试，以及 8 组合成身份浏览器场景。独立复审另外验证了 20 个身份切换微任务顺序和 39 个详情最终应用检查，旧身份的数据不会进入新身份页面。浏览器夹具没有请求生产服务，测试数据不进入真实记忆库。

原 `product_modules.e2e.cjs` 使用旧版页面选择器；未修改基线与本次候选都在相同的首条历史列表选择器处超时。这项旧脚本没有通过，不能据此宣称整套业务验收完成。真实员工的飞书授权点击需以实际浏览器登录结果为准。
