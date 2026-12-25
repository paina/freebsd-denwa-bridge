# freebsd-denwa-bridge

FreeBSD を ONU とホームゲートウェイ（HGW）の間に置き，ひかり電話を HGW に収容するための Ansible Playbook です。自宅のルータで使用している実装から，この機能だけを切り出しています。

```text
NTT NGN ─ ONU ─ [ONU 側 I/F] FreeBSD [HGW 側 I/F] ─ HGW WAN
                                                   ├─ 電話機
                                                   └─ 宅内 LAN
```

- ISC dhclient が NGN から DHCPv6-PD で `/56` を取得します。
- Kea がその中の最も大きい番号の `/60` を HGW に再委譲します。たとえば `2001:db8:1234:5600::/56` なら `2001:db8:1234:56f0::/60` です。
- DNS・検索ドメイン・SNTP・SIP サーバと vendor-specific information を，NGN の応答から HGW に引き継ぎます。
- rtadvd が HGW へ RA を送信します。IPv6 は FreeBSD がルーティングし，IPv4 と ARP は ng_etf で L2 透過します。

## 確認範囲

元の実装は FreeBSD 15.1，Kea 3.2.1，NTT 東日本のフレッツ 光クロスと XG-100NE で使用しています。2026-11-01 に HGW の電話設定取得・アナログ電話からの発信・ファームウェア更新確認を確認しました。**切り出した Playbook 自体は実機に再適用していません。**

NTT 東西のひかり電話を想定した仕組みですが，西日本のひかり電話，ほかの HGW，光ネクストについてはこのリポジトリでの動作確認がありません。地域・回線・HGW の違いに応じた vendor-class，DHCPv6 オプション，RA の確認が必要です。すべての回線への対応を保証するものではありません。

HGW の IPv4 over IPv6 サービスは確認対象外です。特に `/60` への分割が MAP-E などの契約・アドレス割当と両立するとは限りません。PPPoE のフレームも透過しません。

## 仕組み

### IPv4 と ARP の透過

ONU 側と HGW 側の ng_ether に ng_etf を接続し，EtherType `0x0800`（IPv4）と `0x0806`（ARP）だけを相互に転送します。送信元 MAC を保持し，両インタフェースを promiscuous mode にします。IPv6 は `nomatch` から FreeBSD のスタックに渡ります。

このため，FreeBSD 自身はこの 2 本のインタフェースで IPv4 を利用できません。HGW の DHCPv4 や IPv4 のひかり電話通信は NGN まで直接届きます。IPv4 の転送に IP forwarding や NAT は使いません。

### DHCPv6 オプション

確認した東日本の回線では，vendor-class（option 16）に enterprise number `210` と **HGW の WAN MAC** を入れることで，NGN から電話設定を取得できました。DUID は FreeBSD 側の DUID-LL です。電話番号を設定ファイルへ手入力する必要はありません。

| NGN からの情報 | HGW への配布 |
| --- | --- |
| DNS servers（23） | `dns-servers` |
| Domain search（24） | `domain-search` |
| SNTP servers（31） | `sntp-servers` |
| SIP server addresses（22） | `sip-server-addr` |
| Vendor-specific information（17） | `vendor-<enterprise>` の binary sub-option として転記 |

vendor sub-option のコードや内容は決め打ちせず，受け取った TLV を Kea に渡します。HGW に渡す vendor-opts と sub-option は `always-send` を指定しています。東日本で確認した応答には HGW の MAC，電話番号，SIP ドメイン，ファームウェア確認先が含まれました。SIP サーバのアドレスだけでは，HGW 再起動後に電話設定を復元できませんでした。

クライアントはこのほか SIP server names，NTP server（56），information refresh time，AFTR name（64）も要求しますが，これらは現在 HGW へ自動転記しません。DHCPv6 メッセージ全体を中継する実装ではありません。`vendor_enterprise` の既定は `210`（[IANA の NTT 登録番号](https://www.iana.org/assignments/enterprise-numbers/?q=210)）です。

### IPv6 の経路

ONU 側を FIB 0，HGW 側を別の FIB に分けます。設定例では HGW 側を FIB 1 にしています。

| FIB | この Playbook が管理する経路 |
| --- | --- |
| 0 | HGW の `/60` → HGW WAN の link-local，委譲全体の `/56` → blackhole |
| HGW 側 | default → ONU 側で学習した NGN ルータの link-local |

NGN からの下りは FIB 0 で HGW に転送し，HGW からの上りは HGW 側 FIB の default で NGN に戻します。未使用の委譲領域は blackhole にし，default route 経由で返送されるのを防ぎます。ほかの用途で使う部分には別途，より長いプレフィクスのアドレス・経路を設定してください。

`flets_pd/apply --router` が毎分 NDP キャッシュを確認します。NGN ルータが変われば default を更新し，PD クライアントを再起動します。DHCPv6 の更新時には `/60`，Kea 設定，経路を更新します。Kea 設定は `kea-dhcp6 -t` で検証してから置き換えます。

## 導入前の準備

1. 制御ノードに Ansible と ansible-lint を用意し，`ansible-galaxy collection install -r requirements.yml` で collection を入れます。
2. FreeBSD に Python 3 と sudo，SSH でログインして sudo できるユーザを用意します。Playbook は `kea` と `isc-dhcp44-client` をインストールするので，対象機自身のパッケージ取得経路・DNS も必要です。
3. ONU 側と HGW 側の Ethernet インタフェースを用意します。物理 NIC でも VLAN でも構いません。VLAN・lagg・スイッチの設定はこの Playbook の対象外です。例では `igc1` / `igc2` を使い，管理 SSH は別のインタフェースで行います。
4. [examples/rc.conf](examples/rc.conf)，[examples/loader.conf](examples/loader.conf)，[examples/sysctl.conf](examples/sysctl.conf) を参考に，既存設定へ必要な行を取り込み，再起動します。ファイル全体を上書きしないでください。既存の FIB を使っている場合は，HGW 用に空いている FIB を選び，`net.fibs` をそれ以上にします。
5. HGW の **WAN 側** MAC と link-local を，HGW の表示や Router Solicitation のキャプチャなどから確認します。LAN 側の MAC を流用したり，link-local を推測したりしないでください。確認した XG-100NE では WAN の link-local は WAN MAC の EUI-64 でした（設定例も同じ関係です）。手がかりにはなりますが，実機の値で確認してください。

ONU 側は FIB 0・`accept_rtadv`，HGW 側は指定 FIB・`-accept_rtadv` とし，両方で link-local が有効になっている必要があります。`net.inet6.ip6.forwarding=1`，`net.inet6.ip6.rfc6204w3=0`，`net.add_addr_allfibs=0` が前提です。Playbook はインタフェースの存在とこれらの sysctl を検査しますが，インタフェースの FIB 配置・RA 設定は自動変更しません。

pf などを使用する場合は，ONU 側の RA / ND / DHCPv6，HGW 側の RS / ND / DHCPv6 と，NGN・HGW 間の IPv6 転送を許可してください。ホスト自身の SSH などは管理インタフェースへ制限してください。ファイアウォールの設定は含みません。ng_etf で透過する IPv4/ARP はこのホストの L3 フィルタを通る前提にしないでください。

既存の rtadvd・Kea・別の PD クライアントが同じ用途で動いていないことも確認します。この Playbook は `/etc/rtadvd.conf` と Kea の DHCPv6 設定を専有し，keactrl の DHCPv4・DDNS・control agent・netconf を無効にします。**1 ホストに 1 回線・1 HGW の構成専用**です。

## 設定と実行

```sh
cp inventory.example.yml inventory.yml
# inventory.yml を編集する
ansible-lint --offline site.yml
ansible-playbook -i inventory.yml site.yml --syntax-check
ansible-playbook -i inventory.yml site.yml --check --diff
```

`inventory.yml` は Git の対象外です。管理 IP，SSH ユーザ，ONU/HGW 側 I/F，HGW の FIB・WAN MAC・link-local を自分の環境の値に置き換えます。オプションの `pd_prefix` / `ngn_gateway` は期待値との比較用であり，割当を固定する設定ではありません。

差分を確認し，切替を行う人が承認したあとに適用します。

```sh
ansible-playbook -i inventory.yml site.yml
```

適用はサービスの起動・再起動を伴い，電話や HGW 配下の通信が一時停止します。初回の check mode では未インストールのパッケージやサービスを完全には検証できません。ONU と HGW が直接つながった状態で両者と FreeBSD の PD クライアントを競合させないよう，配線・VLAN の切替と適用を組み合わせてください。

RA は確認した回線に合わせて M/O=1，prefix 広告なし，router lifetime 1800 秒，MTU 1500 としています。Kea のリース時間は固定（valid 14400 秒）で，上流のリース残存時間には追従しません。上流リースの失効時はログ記録のみで，下流の委譲や経路を直ちに撤回する処理はありません。

## 確認と切り戻し

対象 FreeBSD で次を確認します（管理 SSH が別 FIB の場合もコマンドの指定 FIB を使います）。

```sh
service flets_passthrough status
service flets_pd status
service rtadvd status
service kea status
setfib 0 netstat -rn -f inet6
setfib 1 netstat -rn -f inet6  # inventory の hgw_fib に合わせる
tail -n 100 /var/log/messages
```

HGW の画面で `/60` の取得と電話の登録状態を確認し，通常の番号への発信・着信を確認します。HGW の再起動後にも電話設定を取得できることを確認してください。古い設定が残っている間だけ動く場合があります。宅内 LAN の IPv6，必要なら契約中の IPv4 over IPv6 も別途確認します。

切り戻しは，cron の `/etc/cron.d/flets_pd` を退避し，`flets_pd`・`kea`・`rtadvd`・`flets_passthrough` を停止・無効化してから，ONU と HGW WAN を元の配線または VLAN で直結します。HGW 側でリンクを張り直し，再取得を確認します。既存の Kea / rtadvd 設定があれば事前のバックアップへ戻します。PD クライアントの停止は DHCPv6 Release を送らないため，HGW が再取得するまで上流経路が残る場合があります。

## 配置されるもの

| パス | 内容 |
| --- | --- |
| `/usr/local/etc/rc.d/flets_passthrough` | IPv4/ARP の netgraph |
| `/usr/local/etc/rc.d/flets_pd` | ISC dhclient の起動と DAD 待ち |
| `/usr/local/etc/flets_pd/` | クライアント設定・hook・apply・render・Kea の雛形 |
| `/usr/local/etc/kea/kea-dhcp6.conf` | 実行時に生成する Kea 設定（mode 600） |
| `/etc/rtadvd.conf` | HGW 向け RA |
| `/etc/cron.d/flets_pd` | NGN ルータの定期確認 |
| `/var/db/flets_pd.lease6`，`/var/db/flets_pd.state` | 上流リースと適用状態 |

リース・生成した Kea 設定・パケットキャプチャには電話番号などが含まれます。これらを公開リポジトリへ追加しないでください。設定例には文書用アドレスと架空の MAC のみを使っています。

## 実装上の制約

- ISC dhclient を使用しています。[ISC はクライアントの保守終了を告知しています](https://www.isc.org/blogs/dhcp-client-relay-eom/)。元の環境では dhcpcd が大量の経路を持つルータ上で routing socket の処理に失敗したため，この実装を継承しています。
- NGN ルータの複数候補からの選択は NDP の状態に依存します。実回線でのルータ交代・プレフィクス変更を含むすべての障害復旧は未確認です。
- BGP，EtherIP，ルータ自身の固定 IPv6 アドレス，管理ネットワーク，アカウントは管理しません。プレフィクス変更時に追従するのは HGW の委譲・関連経路・Kea 設定です。

ローカルのテンプレート検証は `python3 -m unittest discover -s tests -v` で実行できます（Jinja2，PyYAML，shellcheck が必要です）。FreeBSD の netgraph や実回線の代わりになるテストではありません。

## ライセンス

BSD 2-Clause License（[LICENSE](LICENSE)）。
