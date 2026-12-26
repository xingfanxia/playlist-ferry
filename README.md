# playlist-ferry

在 Apple Music、网易云音乐和 Spotify 之间搬歌单，也能搬到另一个地区的 Apple Music 账号。在自己电脑上运行，不经过第三方服务器。

Move playlists between Apple Music, NetEase Cloud Music and Spotify, or to an Apple Music account in another country. Runs on your own computer, with no server in between. [English below](#english)

## 它做什么

- 读 [Hezel](https://hezel.app/) 备份（`.hezel`）、Mac「音乐」App 导出的 `.xml`，或带 `title,artist,album` 列的 `.csv`。CSV 里有 `playlist` 列就按它分歌单，没有就用文件名当歌单名。
- 也能直接读三个平台上的歌单：看里面有什么歌，或存成文件再搬到别的平台。
- 用 Apple 的公开接口补上中文名和时长，所以备份里的 “Joker Xue” 能对上「薛之谦」。只有 `.hezel` 和从 Apple Music 读出来的歌带 Apple 的歌曲编号，能用上这一步；其余来源只按原有文字匹配，中文歌会少对上一些。
- 按歌名、歌手、专辑和时长匹配。尽量不把 Live、伴奏、翻唱、DJ 版当成原曲。缺的歌、以及导入了但建议你核对的歌（标 `check`），都写进一份 CSV。写入之前先看看它。
- 新歌单默认不公开。加 `--replace` 才会覆盖同名歌单，覆盖前先把原来的曲目存下来，可以用 `restore` 还原。
- 中断了再跑同一条命令就能接着来。写完会读回来核对歌曲和顺序。

## 用法

需要 [uv](https://docs.astral.sh/uv/)。

```sh
uv tool install git+https://github.com/xingfanxia/playlist-ferry

ferry match --to netease 备份.hezel              # 只搜索，不改动账号
ferry push  --to netease 备份.hezel --dry-run    # 看看会做什么
ferry push  --to netease 备份.hezel              # 写入；加 --replace 覆盖同名歌单
```

匹配结果、待核对清单和备份都在当前目录的 `ferry-work/` 里。只搬一张歌单用 `--only 歌单名`。

| 命令 | 做什么 |
|---|---|
| `ferry read` | 列出账号里的歌单；加 `--only 歌单名` 看里面的歌，加 `--out 文件.json`（或 `.csv`）存下来 |
| `ferry match` | 逐首搜索，得出匹配结果和待核对清单。不改动账号 |
| `ferry report` | 重新打印每张歌单的匹配数量 |
| `ferry push` | 新建或覆盖歌单，写完读回来核对 |
| `ferry backup` | 把账号里你自己建的歌单全部存成文件 |
| `ferry clear` | 先备份，确认后删掉你自己建的全部歌单。「喜欢的音乐」和收藏的别人的歌单不动。刚导入的也会删，要留下就加 `--keep 备份.hezel` |
| `ferry restore 备份文件…` | 还原歌单，已经删掉的会重新建 |
| `ferry login` | 登录 Spotify 或 Apple Music |

除了 `login`，每条命令都要说明是哪个平台：`read` 用 `--from`，其余用 `--to`，后面写 `netease`、`spotify` 或 `apple`。`clear` 和 `restore` 不支持 Apple Music。

比如把网易云的歌单搬到 Spotify：

```sh
ferry read  --from netease --out 网易云.json
ferry match --to spotify 网易云.json
ferry push  --to spotify 网易云.json
```

**网易云登录**：默认读 macOS 上 [Enji](https://github.com/MCDFsteve/Enji) 的登录信息。也可以用 `--cookie-file` 指定文件，或把含 `MUSIC_U` 和 `__csrf` 的 cookie 放进环境变量 `NETEASE_COOKIE`。这两项可以在浏览器登录 music.163.com 后，从开发者工具的 Application → Cookies 里复制。

**Spotify 登录**：

1. 需要 Spotify Premium。在 [Spotify 开发者后台](https://developer.spotify.com/dashboard)新建一个 App，Redirect URI 填 `http://127.0.0.1:8899/callback`，条款需要你自己看过再同意。
2. 运行 `ferry login spotify --client-id 你的ClientID`，在浏览器里同意授权。不需要 Client Secret。

之后把上面命令里的 `netease` 换成 `spotify`。Spotify 限制了个人 App 每天的搜索量，实测约 650 首就会用完（2026 年 12 月）。用完时会提示，一天后再跑同一条命令即可，已经搜过的不会重来。

**Apple Music 登录**（搬到另一个地区的账号）：

1. 需要付费的 Apple 开发者账号。在[开发者后台](https://developer.apple.com/account/resources)建一个 Media ID，再建一把勾选了 MusicKit 的密钥，下载 `.p8` 文件。
2. 运行 `ferry login apple --key AuthKey_XXXXXXXXXX.p8 --key-id 密钥ID --team-id 团队ID`，在打开的页面里用**目标账号**登录。这个账号要有 Apple Music 订阅。

之后用 `--to apple`。同一首歌在两个地区编号不同时，先用 Apple 自己的对应关系，找不到才搜索。

## 要知道的

- 三个平台都用真实账号写入过，但曲库和账号各不相同，建议先用 `--only` 搬一张小歌单试试。
- 平台拒收某首新歌时，歌单里原来的歌不会被删。加 `--partial` 才会不管这几首、照样覆盖。
- Spotify 歌单里有本地文件或已下架的歌时，不会覆盖或删除它，因为备份还原不了这些歌。Spotify 的「删除」只是从你的资料库移走，关注了它的人还能看到。
- Spotify 的[开发者政策](https://developer.spotify.com/policy)只允许把**你自己的**歌单信息搬去别的服务。它也不让读别人歌单里的歌，`read --all` 会跳过它们。
- Apple Music 里如果已经收藏了别人分享的同名歌单，导入后会看到两张。`push` 会先提醒。
- 网易云部分用的是网页版和桌面版的非官方接口，随时可能变。请只用于自己的账号。
- 网易云歌单里同一首歌只能出现一次，名字最长 40 个字，也不能带 emoji（会自动去掉）。
- 三边都一样：歌单里重复的歌只留第一首。
- Apple Music 的接口只能新建歌单和往后加歌，不能删除、覆盖或改顺序。同名歌单里有别的歌时会跳过，`--replace` 对它不起作用。
- 暂时不能播的灰色歌也会放进网易云和 Spotify 的歌单，CSV 里标 `unplayable`；Apple Music 会跳过它们。
- 目标平台没有的歌搬不过去，见 `ferry-work/*-review.csv`。

## English

Reads playlists straight from the three services (`ferry read --from SERVICE`), or from a [Hezel](https://hezel.app/) backup, a library XML exported from Music.app, or a CSV with `title,artist,album` and optionally `playlist` columns. For songs that carry an Apple ID (from `.hezel` or read from Apple Music) it looks up localized titles and track lengths from Apple, then matches on title, artist, album and length. It tries not to take live, instrumental, cover and DJ versions for the original. Missing songs, and songs it did import but wants you to check (`check`), are listed in a CSV.

```sh
uv tool install git+https://github.com/xingfanxia/playlist-ferry
ferry login spotify --client-id YOUR_CLIENT_ID
ferry match --to spotify backup.hezel            # searches only
ferry push  --to spotify backup.hezel            # writes; --replace overwrites playlists of the same name
```

For Spotify you need Premium and your own app from the [developer dashboard](https://developer.spotify.com/dashboard), with the redirect URI `http://127.0.0.1:8899/callback`. No client secret is needed. Personal apps get a daily search allowance, about 650 songs when we tried in December 2026. When it runs out, run the same command a day later.

For NetEase, sign in at music.163.com, copy the `MUSIC_U` and `__csrf` cookies from your browser's developer tools, and put them in a file for `--cookie-file` or in `$NETEASE_COOKIE` as `MUSIC_U=...; __csrf=...`. On a Mac with [Enji](https://github.com/MCDFsteve/Enji) signed in, nothing is needed.

New playlists are private unless you pass `--public`. Before `--replace` overwrites anything, the old track list is saved under `ferry-work/backups/`, and `ferry restore` puts it back. If the service refuses a new song, the old songs stay in the playlist unless you add `--partial`. Interrupted runs pick up where they stopped. Whatever the destination, try one small playlist with `--only` first.

`ferry read --from SERVICE` lists your playlists, `--only NAME` shows the songs of one, and `--out FILE.json` (or `.csv`) saves them in a form `match` and `push` take, so you can go from any of the services to any other. Spotify's [developer policy](https://developer.spotify.com/policy) allows this for your own playlists only.

`ferry backup --to SERVICE` saves all playlists you own to files. `ferry clear --to SERVICE` does the same, asks, and then deletes them; liked songs and playlists you only follow stay, and `--keep EXPORT` spares the playlists named in a file. Playlists with local files or withdrawn songs are neither deleted nor overwritten, since no backup could bring those back. On Spotify, deleting only takes a playlist out of your library: its followers still see it. Neither `clear` nor `restore` works on Apple Music.

To move to an Apple Music account in another country, create a Media ID and a MusicKit key in your own Apple developer account, run `ferry login apple --key AuthKey_XXXXXXXXXX.p8 --key-id KEY --team-id TEAM`, sign in with the account you are moving **to** (it needs a subscription), and use `--to apple`. Apple's API can create playlists and append to them, but not delete, overwrite or reorder, so a playlist of the same name that holds other songs is skipped. A key made minutes ago may be refused now and then until all of Apple's servers know it; the tool retries.

A song that appears twice in a playlist is kept once. NetEase playlist names are cut to 40 characters and lose their emoji.

The NetEase side uses the unofficial API of its web and desktop players. Use it with your own account only.

## License

MIT
