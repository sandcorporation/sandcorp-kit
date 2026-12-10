"""메일함 연결(spec/modules/mailbox.md). 앱 라벨 `kit_mailbox`.

테넌트가 Microsoft(회사 계정)·Google 메일 계정을 OAuth 로 연결하면 그 계정으로 메일을 보낸다.
연결 시작·콜백은 `sandcorp_kit.mailbox.service`, 공급자 호출은 `sandcorp_kit.mailbox.client`
(`MailboxClient`) 한 곳이다. HTTP 는 `sandcorp_kit.mailbox.http`(`ninja` extra).
"""
