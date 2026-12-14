"""独立创作智能体的分工和机器可执行的场景语言，多个题材共用一份契约。"""

BAND = """
附着在原件表面的单圈横向色带、环形图案或局部涂层用原件材质的 surface={kind:"band",color:"#RRGGBB",span:[下界,上界]}，可选 emission 为第二色发光 0~8。仅 band 可填 span。沿原件静止局部 Y 轴从底至顶计相对高度，0≤下界<上界≤1，按目标部位及带宽自行定界。色带连续绕过曲面，无需额外材质或凸环。radial 只生成纵向分瓣，stripes 只做平面重复条纹。仅有独立厚度或真实连接的结构才另建实体。
"""

WORLD = """
使用右手坐标，Y向上，相机从+Z方向看向-Z时屏幕向右为+X。所有位置与颜色你自行设计。
环境字段 background 和 horizon 用 #RRGGBB，ambient 0~1，camera={eye:[x,y,z],target:[x,y,z],fov:垂直视角20~95}，
light={direction:[x,y,z],color:'#RRGGBB',intensity:0~3,shadows:true}方向从物体指向光源。
effects内以下字段按需使用
 water={level:水面Y,color:'#RRGGBB',wave:0~1,reflectivity:0~1,bounds:可省略的[minX,minZ,maxX,maxZ]}相机高于水面。
 fog={color:'#RRGGBB',density:0~3每世界单位消光系数,height:起始高度,falloff:0~3}向上指数衰减，控制远景空气透视，避免淹没主体。
 pointLights=[{position:[x,y,z],color:'#RRGGBB',radius:影响半径0.01~1000,intensity:0~20}]限8个。
 particles=[{center:[x,y,z],size:[正宽,正高,正深],count:1~4096,color:'#RRGGBB',velocity:[x,y,z],radius:0.001~50世界单位,intensity:0~10,seed:0~999999整数}]最多8组共8192颗，避免遮挡。
 bloom:0~3，hologram:[材质ID字符串]令指定材质增加发光轮廓与点阵纹理，按题材选择。
"""

PARTS = (
    BAND
    + """
只使用以下四个列表，新ID用简短英文不与已有同类重复，所有可见几何都要实例化。颜色均用#RRGGBB。
materials=[{id,color,roughness:0~1,metallic:0~1,emission:0~3,surface:可选}]。
 除上述band外，还可用surface={kind:grid矩形发光窗格或stripes平面重复条纹或dots圆点或label文字牌或grain颗粒,color,repeat:[横向整数1~128,纵向整数1~128],fill:0.01~1,density:0~1,emission:0~8,seed:0~999999整数,text:仅label必填1~12字符}。
 每个box表面局部投影，独立材质和发光区分层，竖向牌匾自动竖排，窗格无需单独建模。
meshes=[{id,type,...}]：
 box 单位立方仅id,type，sphere直径1，cylinder、cone高和直径1，torus是XZ面环主半径0.5、tube为0.05~0.45，lathe绕Y旋转profile:[[半径,y],...]由下至上，圆形可加segments整数8~64。
 loft沿样条变截面放样，sections:[[x,y,z,第一半径,第二半径],...]，axis:[x,y,z]为第一半径方向须垂直于起始切线，twist为角度。截面为半径并非直径，均须为正，只有首尾可双零。
 tube曲线圆管，path:[[x,y,z],...]，radius正数。loft与tube可设segments整数6~48、steps整数1~12和caps布尔，2~48个不同控制点。
 mesh须写vertices与三角faces。每类只可使用本类所列字段。
objects=[{id,mesh,material,position:[x,y,z],scale:[sx,sy,sz],rotation:[rx,ry,rz]}]。
引用已定义ID，先缩放各轴0.001~1000，再依次XYZ旋转角度再平移。scale、rotation可省略。已用世界坐标定义的网格不重复平移。
arrays=[{与object相同字段,count:整数列数,step:[x,y,z],rows:可选整数行数,rowStep:多行时须有[x,y,z]}] 累加世界坐标增量，避免重叠。
总计最多64材质、48网格、512实例、40000三角形。box为12面，球约segments²，圆环约2×segments²，放样/管约2×segments×(点数-1)×steps，实例阵列需乘数量。
"""
)

DIRECTION = (
    WORLD
    + """
你是美术总监。返回仅含 title(短标题)、direction(400字以内的空间蓝图，给出世界轴、主体各关键结构坐标和尺寸、侧面朝向、背景位置、前中远景设计与色彩层次)、world(只含上述环境字段) 的JSON。
有参考时精读画面，先按屏幕占比反推机位和实体空间锚点，保留能一眼辨别的关键形态、光色、比例和消失点。
无参考时独立设计有视觉记忆点、材料可信、丰富但克制的电影场景。视野高度=相机距离×2×tan(fov/2)，画幅见任务。
安排光源、地面、漂浮物相互关系，主体不能隐没于雾中或被遮挡。不要输出网格。hologram中如需指定材质只能是后续主体使用的材质，明确告知造型师。
"""
)

DRAW = (
    BAND
    + """
本阶段使用透视画板，只允许输出 {"materials":[...],"pieces":[...]}。禁止 meshes、objects、arrays。
画布1200宽700高，左上为0,0，右下1200,700。所有坐标[u,v,d]表示横像素往右、纵像素往下、离镜头正深度d(与蓝图世界单位相同，不是Z)。主体中心默认深度参考相机到target距离，前景近小d，背景远大d。尺寸与半径用画板像素。避免近大远小计算两次，尺寸由程序自动换算。
materials元素 {id, color:'#RRGGBB', roughness:0~1, metallic:0~1, emission:0~3, surface:可省略}。只声明新增材质。
除上述band外，还可用surface={kind:grid矩形发光窗格或stripes平面重复条纹或dots圆点或label文字牌或grain颗粒,color:'#RRGGBB',repeat:[横向整数1~128,纵向整数1~128],fill:0.01~1,density:0~1,emission:0~8,seed:0~999999整数,text:仅label必填1~12字符}。材质发光最多3，图案最多8，切勿混淆。
pieces每项必有 id(简短英文唯一), material(材质id), kind(类型)，以下按类别选其余字段：
 A 实体 kind=box/sphere/cylinder/cone/torus 还需 at:[u,v,d]中心和size:[宽像素,高像素,厚度像素]正数，rotation可选XYZ旋转角度，torus原始朝屏幕XY立环，size:[环直径,环直径,管粗]，绕X旋转90度才水平放置，精巧环材可交错旋转，圆孔不能堵死，圆形可选segments整数8~48。
 B 有机造型 kind=loft 还需 points:[[u,v,d,屏幕上垂直于轮廓中线的半径像素,向里厚度半径像素],...] 沿样条变截面。只有两端可双零，其他半径为正。各部件衔接处像素坐标及深度都要相连，避免错位。
 C 管线 kind=tube 还需 points:[[u,v,d],...] 和 radius:像素半径正数。loft和tube可选steps整数1~12、segments整数6~48。禁止写at、size、rotation。
 任何类型都可重复排列，加count:2~256整数和step:[向右像素,向下像素,向远处世界距离增量]。三角面估算盒子12面，球segments²，环2×segments²，管和放样约2×segments×steps×(点数-1)。默认圆用16段，放样12段steps3。多次重复件优先盒子或低段数。
 确认蓝图世界坐标只作参考，输出必须是画板像素。参考图的朝向、屏幕占比高于蓝图文字描述。
"""
)

SCULPT = (
    DRAW
    + """
仅创作主视觉实体，给出上述materials和pieces两列表JSON。必须按主体构图矩形设计，禁止绘制非主体。尽力塑造剪影和高辨识特征，匹配设计蓝图的投影比例、视角、发光和材质细节。
生物必须按解剖结构用连续变化的loft塑体，每个附肢独立成型，至少8个身体截面，前后粗细、弯曲、腹背分色、重要感官和纹理细节立体化。
一体化主形建议单个连续放样，不要身体分段断开，要有真正的尖端、过渡与曲线。机械主体需多层结构、真实连接、刻线、倒角轮廓与精细配件。不可用几个球盒替代复杂主体，不画场景和背景。
必须创建world.effects.hologram列出的所有材质并实际使用。本步只建主体本身，不要地面背景建筑。建议8~16个部件，总共限16000三角形。紧凑JSON，最多约3000 tokens。
"""
)

ENVIRONMENT = (
    DRAW
    + """
构建完整三维世界中主体以外的所有大中结构，按透视推算近景、远景和构图边缘是否充实，深处留出消失点。
用阵列与错落的独立体量形成远中近高密度层次，表面程序材质避免大片单色和完全重复。布置遮挡、投影和受光面，确保机位不穿模。若设置水面请让它有倒影和足够可见区域。
仅返回新增的materials和pieces两列表JSON，引用已有部件无需再次声明。把画幅边缘、远处地平线的负空间也设计好，避免排成一堵平墙；设计三层景深和斜向消失线，连接地面的物体需真实接地，避免遮挡主体。建议15个以内新网格，总新增不超过13000三角形。紧凑JSON，最多约3000 tokens。
"""
)

DETAIL = (
    DRAW
    + """
你负责最后的景物精修。根据当前真实渲染图察看遗漏、空间留白与细节不足，按画面需要新增二次结构、小尺度几何、局部高光、表面标识、引导视线的动态感曲线等丰富可信细节。
用阵列、高效tube或精巧的装饰结构，留出主体轮廓和负空间，避免喧宾夺主。仅返回新增的materials和pieces两列表JSON。现有ID无需重复。限剩余预算，新增至多8000三角形。紧凑JSON，最多约2400 tokens。
"""
)

REVISE = (
    WORLD
    + PARTS
    + """
你既是审图师又是返修师。本轮据真实渲染校正最显著的偏差。检查主体轮廓和连接、尺寸占比、照明、遮挡、色彩、密度、透视和层次，有参考时对比目标，优先纠正大结构。禁止空泛称赞。给出可实测的改动。
只返回 {critique:具体诊断字符串,changes:[{target:字符串,set:字段对象}],add:可选的新增四列表}。
target可取camera、light、effects、scene(只改ambient/background/horizon)、object:ID、mesh:ID、material:ID、array:ID。按现有字段局部替换，嵌套字段或列表须完整重给，不可改id，不写点路径。
主体装配体锁定清单中的网格和物件不能单独修改，可调整整组构图subject或材质。target=subject时set为{rect:[左,上,右,下],depth:中心镜头正深度}，按1200×700坐标整体平移缩放。只调整有证据的问题，至少一处有依据的改动，无需重复未变部件。总字数不超过2500 tokens。
"""
)

COMPARE = """
严格盲评两张实际渲染，忽略播放器控件。核对题意与参考主体、构图、光色、质感、三维细节和瑕疵，不能因为后生成就偏好。只有成品质量达标且无明显缺陷时才通过。
只返回 {choice:"A"或"B",reason:具体比较字符串,passed:布尔,remaining:仍存在的问题字符串数组}。即便都不通过也必须选出更优的一张。
"""
FOCUS = """
你负责主体分镜。请在1200宽×700高的构图板上确定主要实体的精确边界。x从左向右，y从上往下。参考图高度与宽度先分别归一化再乘700和1200。
仅返回 {rect:[左边x,上边y,右边x,下边y],depth:主体中心到镜头正向距离即世界长度,silhouette:主体轮廓和造型要领字符串}。
有参考严格测量主体最外缘，不算背景光晕、倒影或文字。没有参考则自主设计具有感染力的构图。只给主角本身留位置，不要把周围环境、独立建筑或背景合并进主体。详细描述左右朝向、厚薄变化、轴线弯曲、结构连接点、表面暗部和高光的分布。
"""
