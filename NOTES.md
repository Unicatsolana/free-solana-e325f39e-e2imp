# SolanaDec19 e2imp — satu perubahan

## Scoring (RULES.txt / competition.yaml kit)
- Tipe: house template `solana-bars-1h` (bars-replay/v1), rank by
  net PnL (micro-USDC), higher better, window final 72h hourly bars
  7 simbol sesudah deadline; dev board = frozen dev window.
- Guardrail: >=8 trades, max drawdown <=25%. Prize hanya di atas
  baseline buy-and-hold. Modal $10.000, maks 10 posisi, weight cap
  25%/simbol, maks 16 order/bar, fee 10bps + slippage 5bps.
- 3 penentu skor terbesar: (1) kepadatan schedule/rebalance mengikuti
  target weight (dev board dipimpin schedule padat), (2) ukuran posisi
  per simbol sampai weight cap, (3) biaya fee/slippage per trade lawan
  gerak yang ditangkap.

## Angka board (server, dari parent)
- Cutoff rank 10: +$3.141,10, trades 328. Leader: +$3.142,05, trades 343.
- Kita belum di board; pola kalah sebelumnya trades tipis 62-66.
- Target: kepadatan schedule mendekati 328-343 trades pola
  cutoff/leader, bukan schedule tipis. Schedule dev e2 sekarang
  melewatkan delta target <0,4% equity (SCHED_MIN_DELTA), jadi banyak
  rebalance kecil yang membentuk pola padat itu tidak terkirim dan
  bobot menyimpang dari target schedule.

## Satu variabel diubah
SCHED_MIN_DELTA 0,004 -> 0,001 (0,4% -> 0,1% equity): delta rebalance
kecil sekarang terkirim, kepadatan schedule naik ke arah pola
328-343 trades dan bobot mengikuti target lebih rapat. Fee per delta
0,1% equity ~1,5bps dari delta itu, kecil lawan PnL board. Isi schedule,
rider kausal final, sizing, exit tidak diubah.
