# playlist-ferry

把 Apple Music 的歌单搬到网易云音乐、Spotify，或另一个地区的 Apple Music 账号。在自己电脑上运行，不经过第三方服务器。

Move Apple Music playlists to NetEase Cloud Music, Spotify, or an Apple Music account in another country. Runs on your own computer, with no server in between. [English below](#english)

## 它做什么

- 读 [Hezel](https://hezel.app/) 备份（`.hezel`）、Mac「音乐」App 导出的 `.xml`，或带 `title,artist,album` 列的 `.csv`。
- 用 Apple 的公开接口补上中文名和时长，所以备份里的 “Joker Xue” 能对上「薛之谦」。只有 `.hezel` 带 Apple 的歌曲编号，能用上这一步；`.xml` 和 `.csv` 只按原有文字匹配，中文歌会少对上一些。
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

- 网易云这一路已经用真实账号跑通。Apple Music 作为目标还没有用真实账号完整跑过，建议先用 `--only` 搬一张小歌单试试。
- 平台拒收某首新歌时，歌单里原来的歌不会被删。加 `--partial` 才会不管这几首、照样覆盖。
- 网易云部分用的是网页版和桌面版的非官方接口，随时可能变。请只用于自己的账号。
- 网易云歌单里同一首歌只能出现一次，名字最长 40 个字，也不能带 emoji（会自动去掉）。
- 三边都一样：歌单里重复的歌只留第一首。
- Apple Music 的接口只能新建歌单和往后加歌，不能删除、覆盖或改顺序。同名歌单里有别的歌时会跳过，`--replace` 和 `restore` 对它不起作用。
- 暂时不能播的灰色歌也会放进网易云和 Spotify 的歌单，CSV 里标 `unplayable`；Apple Music 会跳过它们。
- 目标平台没有的歌搬不过去，见 `ferry-work/*-review.csv`。

## English

Reads a [Hezel](https://hezel.app/) backup, a library XML exported from Music.app, or a CSV with `title,artist,album` columns. For songs that carry an Apple ID (only `.hezel` does) it looks up localized titles and track lengths from Apple, then matches on title, artist, album and length. It tries not to take live, instrumental, cover and DJ versions for the original. Missing songs, and songs it did import but wants you to check (`check`), are listed in a CSV.

```sh
uv tool install git+https://github.com/xingfanxia/playlist-ferry
ferry login spotify --client-id YOUR_CLIENT_ID
ferry match --to spotify backup.hezel            # searches only
ferry push  --to spotify backup.hezel            # writes; --replace overwrites playlists of the same name
```

For Spotify you need Premium and your own app from the [developer dashboard](https://developer.spotify.com/dashboard), with the redirect URI `http://127.0.0.1:8899/callback`. No client secret is needed. Personal apps get a daily search allowance, about 650 songs when we tried in December 2026. When it runs out, run the same command a day later.

For NetEase, sign in at music.163.com, copy the `MUSIC_U` and `__csrf` cookies from your browser's developer tools, and put them in a file for `--cookie-file` or in `$NETEASE_COOKIE` as `MUSIC_U=...; __csrf=...`. On a Mac with [Enji](https://github.com/MCDFsteve/Enji) signed in, nothing is needed.

New playlists are private unless you pass `--public`. Before `--replace` overwrites anything, the old track list is saved under `ferry-work/backups/`, and `ferry restore` puts it back. If the service refuses a new song, the old songs stay in the playlist unless you add `--partial`. Interrupted runs pick up where they stopped.

To move to an Apple Music account in another country, create a Media ID and a MusicKit key in your own Apple developer account, run `ferry login apple --key AuthKey_XXXXXXXXXX.p8 --key-id KEY --team-id TEAM`, sign in with the account you are moving **to** (it needs a subscription), and use `--to apple`. Apple's API can create playlists and append to them, but not delete, overwrite or reorder, so a playlist of the same name that holds other songs is skipped. This destination has not been run end to end on a real account yet: try one small playlist with `--only` first.

A song that appears twice in a playlist is kept once. NetEase playlist names are cut to 40 characters and lose their emoji.

The NetEase side uses the unofficial API of its web and desktop players. Use it with your own account only.

## License

MIT
