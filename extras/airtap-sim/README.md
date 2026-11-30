# airtap-sim：仿真手机 + 手机操作 Agent

照着 [Airtap](https://topai.tools/t/airtap-ai) 的工作方式做的学习练习。Airtap 是这样用的：你发消息，它在云端一台 Android 手机上像人一样点、输、滑，帮你把事办完。这个练习把同样的流程放在一台**纯软件模拟的手机**上跑通。跟书里第 6 章 AndroidWorld / T3A 实验是一类东西：看无障碍树，再选动作。

> 为什么不用真 Android？当前的云端容器没有硬件虚拟化（没有 `/dev/kvm`），Android 模拟器跑不起来。仿真手机里 App 的逻辑、屏幕和滚动都是真的，只是没有图形像素。

## 对照：Airtap 的功能 → 这里怎么实现

| Airtap | 这里 | 代码 |
|---|---|---|
| 每个用户一台云端 Android | `Phone`：4 个 App（豆豆咖啡、省钱券、便签、设置），一屏只显示 6 行，看不到的要滑动 | `phone.py` |
| 用 iMessage / 短信 / Telegram 给它发指令 | 网页聊天框，或命令行 `cli.py` | `server.py`、`cli.py` |
| 像人一样点、输、滑，不调用 App 的 API | Agent 只能用 `tap / type_text / scroll / back / home / open_app` | `planners.py` |
| 网页上实时看手机画面 | 左边的手机画面每 0.6 秒刷新一次，你也可以亲手点 | `static/index.html` |
| 不碰密码和支付字段 | `Guard` 拦截 Agent 往敏感字段里输入；付款按钮会暂停，等你点「批准」 | `agent.py` |
| 退出登录就清空会话 | 设置 → 退出登录，整台手机恢复出厂状态 | `Phone.wipe()` |
| 做成功的任务可以变成定时例程 | 把成功任务的动作序列录下来，按间隔重放；界面变了重放失败，就退回让 Agent 重新做一遍；付款照样要你批准 | `agent.py` |

## Agent 的"大脑"有两种

- **规则模式**（默认，不需要 Key）：能听懂几类预设指令，比如点咖啡、领券、记便签、开关设置、登录、查订单，多件事可以用"然后"连起来。它会根据屏幕的变化做反应，看不到目标就往下滑。
- **Claude 模式**：每一步把屏幕的文本树发给 Claude，Claude 通过工具调用给出下一个动作，任意指令都能处理。用的是 Messages API 的手动工具循环，一轮只允许一个动作（`disable_parallel_tool_use`），每个工具都开了 `strict`，还开了服务端拒答回退（`fallbacks: "default"`）和提示缓存。

## 运行

```bash
cd extras/airtap-sim
python server.py                 # 打开 http://127.0.0.1:8765
python cli.py "领取所有优惠券，然后点一杯大杯冰燕麦拿铁，备注少冰"
python -m unittest -v test_sim.py
```

规则模式只用 Python 标准库，不需要装任何东西。要用 Claude 模式：

```bash
pip install -r requirements.txt
export ANTHROPIC_API_KEY=...     # 或者：cp env.example .env，填好后执行 set -a; . ./.env; set +a
python server.py --planner claude
```

## 可以试的指令

- `领取所有优惠券，然后点一杯大杯冰燕麦拿铁，备注少冰`：要跨两个 App；领券时要往下滑；优惠券会在结算时自动抵扣 5 元；付款前会停下来等你批准。
- `用账号 alice 登录，密码 123456`：用户名会填好，但填密码这一步会被拦截，需要你在手机画面上亲自输入。
- `记一条便签：周五交周报，然后打开深色模式`
- 任务成功后，在右边"任务与步骤"里点「存为例程」，再到例程里点「立即执行」，看它怎么重放。

## 文件

```
phone.py      仿真手机：屏幕渲染、tap/type/scroll/back/home、退出登录清空
planners.py   规则大脑 + Claude 大脑（系统提示、工具定义）
agent.py      运行时：Guard 安全守卫、任务循环、付款确认、例程录制与重放
server.py     网页服务（只用标准库）
cli.py        命令行入口
static/       网页控制台
test_sim.py   离线测试（Claude 大脑用假客户端测）
```

## 可以继续练的方向

- 加一个 Telegram 机器人当消息入口，对应 Airtap 的"发短信就能用"。
- 让 Claude 模式也能看截图：用 Playwright 渲染手机画面，作为图片传给 Claude。
- 用第 6 章 AndroidWorld 的方法给这台手机写一套带参数的任务和评分，比较规则模式和 Claude 模式。
