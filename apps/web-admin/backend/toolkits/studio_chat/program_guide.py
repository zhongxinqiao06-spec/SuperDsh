"""仅在工作稿和自由程序工具均可用时，说明离线编程的调用与验收约定。"""

# 预设只需能正确启动或恢复编程。完整手册通过首段写入或模块目录回执按需提供。
PROGRAM_ENTRY = """【实时程序】游戏、仿真、自定义交互或指定 Three.js/WebGL/GLSL 的离线程序，直接用 studio_chat_program。独立实现玩法与镜头。结构化媒体的机位、面数、时间线和打包规则不适用于此路线。
新作先确定标题、核心任务与测试视口（未指定时可用 960×540），立即用 studio_chat_draft 建稿，brief 简短，保留原题所有要求。收到 draftRef 再设计整体空间、玩法、主角、光线、机位与模块。续改使用指定的已有工程和基线。
首段调用 action=write，仅传 draftRef、name、code。写纯 JS，已内嵌 THREE r128、root、Studio，可用 Studio.stage({fov:57,far:6000}) 建立共享舞台。首段回执提供运行库和试玩指南。续改用 action=read、projectRef 列目录及指南，再按模块 patch，实际 test 后复核。"""

PROGRAM_GUIDE = """
【构图与制作】首段建立渲染舞台与共享坐标，按依赖实现完整 JS。尽早让首屏可运行，用真实镜头验证主体剪影、地标、路线、前中远景和 HUD 留白，再细化分件、连接、倒角、材质与接触阴影。地面、植被、通行与相机共用世界坐标。主观视角检查眼点、前向净空与仪表遮挡。
自主编写几何、GLSL、光影、运动、交互和音效。主体和近景可高面建模，按轮廓曲率、屏幕尺寸、可接近距离和实测性能决定细节。远景用分级网格、实例化和材质复用，保留空气透视。只创建题意需要的环境。
【调用】用 studio_chat_program 对应的实际工具名。action 取下列动作名，每次只传该动作的字段，省略无关字段。工程引用逐次使用最新返回的 projectRef。
• write(draftRef,name,code) 首段，write(projectRef,name,code) 追加新模块。name 用英文字母开头，限字母、数字、下划线和连字符，最多26字符。code 为非空纯 JS。工程最多28段，每段至多32000字符，模块列表编码后至多320000字节。
• read(projectRef) 列模块，read(projectRef,name) 读原文，续页传 read(projectRef,name,offset)，offset 取 nextOffset。
• patch(projectRef,changes) 精确修改，changes 是1至16项的原生数组，每项仅 {name,old,new}。old 为同一父稿中唯一原文，含空白换行，1至12000字符。new 至多24000字符，可为空。合并重叠修改。顶层不传 name、code。
• test(projectRef,steps) 实际操作并截图。steps 是1至6项的原生数组，每项只选 {key,ms,expect} 或 {x,y,ms,expect}。ms 为60至3200的整数，合计不超过9000毫秒。点击用视口内整数像素坐标。key 可用单个英文字母、数字、ArrowUp、ArrowDown、ArrowLeft、ArrowRight、Space、Shift、Enter、Escape、Tab，最多三个不同键用 + 组合，如 w+Shift。
每帧更新 window.studioState，前24项用真实有限数值、布尔或不足50字符的字符串。expect 填操作前已存在且按住期间应改变的字段名，如 steps=[{"key":"w","ms":1600,"expect":"speed"},{"key":"c","ms":500,"expect":"view"}]。按真实玩法选动作，先测核心控制与机位，预留步骤验证任务。不得伪造状态。
【运行】已内嵌 THREE r128、root 和 Studio。模块按写入顺序共享严格作用域，变量就绪后启动主循环。区分 JS 与 GLSL 的作用域、内置函数、向量分量和保留字。无 import、script 标签、eval、内联事件或联网。用 addEventListener，窗口自适应，键盘直接可用，按需支持触控，手势后启动 Web Audio。本会话授权图片可用普通引号字面量 'studio:image_完整摘要'，不可动态拼接，最多4张，内联 PNG 共128 KiB，超大图自动等比缩小。
【可选运行库】可组合或自写。以下均为示例，尺度、风格、种子和配色自主设计。
• Studio.stage({fov:57,far:6000}) 返回 {renderer,scene,camera}，含画布、resize、阴影，Y 向上，光源和循环自写。Studio.bevel(w,h,d,r) 返回圆角盒几何，Studio.noise(x,z) 为0至1连续噪声，Studio.glow(color,size) 返回加色精灵。
• Studio.sky(scene,{stars:1,aurora:1}) 返回逐帧调用的函数 (camera,time秒,day白昼系数)，同步场景灯光与雾。Studio.surface(scene,{size:5000,y:0,ice:1,reflect:.65}) 返回 {mesh,update}，主渲染前用 update(renderer,camera,time秒) 更新镜面，区分冰裂、积雪与水波。
• Studio.ridge(scene,{radius:900,height:330,seed:3}) 加入远山。const land=Studio.terrain(scene,{width:240,depth:180,height:72,segments:144,erosion:.65,strata:.6}) 加入含冲沟和岩层的地块。base(localX,localZ) 可自定局部高度，detail:0 保留基形。land.heightAt(x,z) 取当前三角面世界高度，越界夹到边缘，先核对范围。多块地形检查接缝。
• Studio.forest(scene,{ground:land,points:[[x,null,z,树高]],form:'broadleaf',variants:3})，form 可选 broadleaf、conifer、palm。按群落分批，规划林带、空隙、分枝和分层叶簇，避免单球或单锥树冠。单树用 scene.add(Studio.tree({height:9,form:'conifer'}))。
• Studio.rocks(scene,{ground:land,points:[[x,null,z,半径]],strata:.8,erosion:.5,snow:0})。林地与岩群的 y 为 null 时贴地，数字为固定高度。ground 也可传高度函数或带 heightAt(x,z) 的对象，动态地形更新后递增对象 version。Studio.rockGeometry(options,level) 和 Studio.treeGeometry(options,level) 返回单位几何，材质用 vertexColors:true，level 0近1中2远。分级组件初始化一次，实测 geometry.environment 的 tree、terrain、rock 档位与 faces，面数不能代替画质判断。
【实测与返修】给关键组和 Mesh 设置稳定的 name。mesh.userData.studioRole 可用 primary、terrain、solid、anchor、effect、free。仅需直接接触的刚性件才设 part.userData.studioAttachTo=support.id，支撑须为另一真实 Mesh。
• 查 errorsAt 的 module、moduleLine 和着色器编译日志。看 geometry.status、invalid、connections、examples，核对顶点、变换、接缝和灯光输入。connections.detached 要验证装配意图。大面积发黑先查光源强度、颜色和初始化，再判断曝光。
• 结合 observations、overlap 与 geometry.sight 的帧号、命中对象、距离和射线数，检查遮挡、路径和界面。focusWhitePct>12、focusBlackPct>48 或 focusContrast<13 提示核查中下区域，结合多机位证据判断。
• 每次精修针对具体缺陷，先 read 再局部 patch。用 test 返回的受保护 projectRef 作父稿，保留 requiredSteps 的顺序、输入、时长与断言，只在余量内追加。重放同操作并比较证据。不得删件、移目标、放宽玩法门槛或另开分支规避验证。单纯超时先原样重试。
• 持续根据新增证据修正，停滞时换诊断方法，退步时保留较好候选。用通过的 interaction_ 引用按会话能力复核候选。说明实测范围、partial 或 unavailable 的缺项与遗留问题。按键或像素有变化不能证明美术合格或任务通关。
"""
