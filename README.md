# 세력 매집 레이더 봇 (whale-radar)

4시간마다 바이낸스 USDT 마켓 상위 80개를 스캔해서
③압축완료 / ④발사트리거 단계 진입 코인을 텔레그램으로 알림.

## 설치 (swing_bot과 동일 패턴)
1. GitHub에 새 리포 생성 → 이 폴더 내용 전체 푸시
2. Settings → Secrets and variables → Actions 에 등록:
   - TELEGRAM_BOT_TOKEN
   - TELEGRAM_CHAT_ID
3. Actions 탭에서 "Whale Accumulation Radar" → Run workflow 로 즉시 테스트

## 조정 포인트 (whale_radar_bot.py 상단)
- TOP_N          : 스캔 코인 수 (기본 80)
- INTERVAL       : "1h" / "4h" / "1d"
- ALERT_MIN_STAGE: 3=압축완료부터, 4=발사트리거만
- COOLDOWN_HOURS : 동일 단계 재알림 쿨다운 (기본 24h)

## 알림 로직
- 단계가 올라간 순간에만 발송 (state/whale_state.json 커밋으로 기억)
- 오전 8~9시(KST) 실행분에는 매집점수 TOP10 요약도 추가 발송
