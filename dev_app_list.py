"""하단 개발자 앱 목록 — 자동 생성 파일. 손으로 고치지 않는다.

원본: mini-apps/_shared/dev_app_list.json
만든 곳: tools/sync_dev_app_list.py --sync
목록을 바꾸려면 json 을 고치고 --sync 를 다시 돌린 뒤 배포한다.
"""

DEV_APP_LIST_VERSION = "5856c6394b11f3c6"

# id · label · url · kind(game|mini-app|web) · order
DEFAULT_DEV_APPS = [
    {
        'id': 'game-yongho-yuhui',
        'label': '🎮 용호유희',
        'url': 'https://the-way-of-big-fury-prototype.driedgoat8.chatgpt.site/',
        'kind': 'game',
        "order": 1,
    },
    {
        'id': 'mini-app-messenger',
        'label': '💬 전용 메신저',
        'url': 'pickle://mini-app?id=fa4b343f-bd39-4d6a-9f53-b5af814faa72',
        'kind': 'mini-app',
        "order": 2,
    },
    {
        'id': 'mini-app-travel-planner',
        'label': '✈️ 여행 계획 및 비용',
        'url': 'pickle://mini-app?id=cb5ad903-4dd3-49af-a761-adb469ee206b',
        'kind': 'mini-app',
        "order": 3,
    },
]
