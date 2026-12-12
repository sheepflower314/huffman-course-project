# 字节级 Huffman 压缩与解压

高级算法设计与分析课程大作业，参考题 04。工具读取任意文件的原始字节，以课件的树路径编码为基线，在相同的 Huffman 码长上实现规范化码字。两种模式都生成可独立解码的二进制文件。

## 运行一次压缩与解压

需要 Python 3.10 或更高版本，仅使用标准库。从本目录运行以下 PowerShell 命令。若 Windows 通过 Python 启动器安装，可用 `py -3` 替换 `python`。

```powershell
python --version
python main.py encode student_data/04_huffman/demo_input.txt --mode path --out work/path.huf --codes work/path.codes.tsv --stats work/path.stats.tsv
python main.py encode student_data/04_huffman/demo_input.txt --mode canonical --out work/canonical.huf --codes work/canonical.codes.tsv --stats work/canonical.stats.tsv
python main.py decode work/path.huf --out work/path.txt
python main.py decode work/canonical.huf --out work/canonical.txt
fc.exe /b student_data\04_huffman\demo_input.txt work\path.txt
fc.exe /b student_data\04_huffman\demo_input.txt work\canonical.txt
```

输出目录会自动创建。`--codes` 输出字节值、频数、实际码字。`--stats` 会额外解压到临时文件，逐字节比较成功后才写入统计表。`decode` 从压缩文件本身识别模式并还原内容。两个 `fc.exe` 的退出码均应为 0。Linux 或 macOS 可用 `cmp` 代替 `fc.exe /b`。

样例 `AAAAABBC` 共 8 字节。树路径版的 A、B、C 分别用 `1`、`01`、`00`，规范版用 `0`、`10`、`11`。两者正文都是 11 位，补齐后占 2 字节。加上文件头分别为 **32 字节和 31 字节**。仓库的 [样例输出](results/demo/) 可直接检查。

## 对比两种解码器

`decode` 默认使用前缀查表。下面对同一个压缩文件分别执行查表和逐位解码，并比较还原文件。

```powershell
python main.py decode results/demo/canonical.huf --decoder table --out work/table.txt --stats work/table.decode.tsv
python main.py decode results/demo/canonical.huf --decoder bitwise --out work/bitwise.txt --stats work/bitwise.decode.tsv
fc.exe /b work\table.txt work\bitwise.txt
```

解压的 `--stats` 记录总耗时 `decode_ms`、按还原字节数计算的吞吐量 `throughput_mib_s`、前缀表构建耗时 `table_build_ms` 和命中率 `prefix_hit_rate_pct`。命中率按直接查表输出的字节数除以总还原字节数计算，逐位模式的查表指标留空。两种解码器均支持现有的树路径和规范 `.huf` 文件。

要复现六份课程数据的配对实验，运行以下命令。每份原文件只压缩一次，两种解码器交替读取同一个规范 `.huf`，每种解码器跑三次并逐字节校验。

```powershell
python benchmark.py --compare-decoders --runs 3 --out work/decoder_benchmark.tsv
```

正式实验的 36 次校验均通过。按耗时中位数计算，查表版的解码速度为逐位版的 **1.27 至 2.30 倍**，前缀命中率为 **97.52% 至 100%**。[解码器配对实验数据](results/decoder_benchmark.tsv)

## 算法与文件格式

1. 第一遍按 64 KiB 分块统计 0–255 各字节的频数。按频数、字节值将叶节点排序，放入第一个队列。每次在叶队列和合并队列的队首取出最小权重的两个节点，合并后放回合并队列末尾。权重相同优先取叶节点，先取出的节点为左孩子。
2. `path` 模式沿树向左写 0、向右写 1。`canonical` 模式保留每个叶节点的深度，按（码长，字节值）升序重新分配码字。首个码字的整数值为 0；后续码字由前一码字加一，再按新旧码长差左移得到。单一符号约定使用一位的 `0`，空文件使用空表。
3. 第二遍读取输入，查每个字节的码字，使用位缓冲区连续打包写入。解码器从文件头恢复码表并构造解码树。默认解码器用接下来的 8 个有效位索引 256 项前缀表，命中就输出一个字节并消耗该码字的实际位数。较长码字以及末尾不足 8 位的情况沿解码树逐位处理。解码端核对正文位数、补零和还原长度。

| 文件部分（从头到尾） | 树路径版 | 规范版 |
|---|---|---|
| 固定头（23 字节，大端） | `HUF1` 4 字节、模式 0 占 1 字节、原始长度和正文有效位数各 8 字节、符号数占 2 字节 | 布局相同，模式为 1 |
| 符号表 | 按字节值升序，每项保存 1 字节符号和 1 字节码长 | 相同 |
| 实际码字 | 按符号表顺序连续打包，末尾补零至整字节 | 由码长和符号顺序恢复，此字段占 0 字节 |
| 正文 | 按原文顺序拼接码字，高位在前，末尾补零 | 相同规则 |

设第 i 个符号出现 fᵢ 次、码长为 ℓᵢ。两种模式的正文有效位数均为 Σ fᵢℓᵢ。相对本项目的显式码表，规范版省下的头部字节数恰为 ⌈Σ ℓᵢ / 8⌉，这里的求和对每个不同符号只算一次。若另用序列化树等方式保存基线码表，节省值也会变化。

## 复现实验

先用上面的 8 字节样例确认码表、正文位数和无损还原结果。再用下面的命令在 1 MiB 与 5 MiB 的偏斜数据上各跑两种模式。每次运行都生成 `.huf`、解压文件、码表和统计表，并用 `fc.exe /b` 比对原文件和解压文件。

```powershell
$dataDir = 'student_data\04_huffman'
$outDir = 'work\course-check'
foreach ($sample in 'medium_1MiB_skewed', 'large_5MiB_skewed') {
    $source = "$dataDir\$sample.bin"
    foreach ($mode in 'path', 'canonical') {
        $dest = "$outDir\$sample.$mode"
        python main.py encode $source --mode $mode --out "$dest.huf" --stats "$dest.stats.tsv" --codes "$dest.codes.tsv"
        if ($LASTEXITCODE -ne 0) { throw "压缩失败：$sample ($mode)" }
        python main.py decode "$dest.huf" --out "$dest.restored.bin"
        if ($LASTEXITCODE -ne 0) { throw "解压失败：$sample ($mode)" }
        fc.exe /b $source "$dest.restored.bin"
        if ($LASTEXITCODE -ne 0) { throw "逐字节比较失败：$sample ($mode)" }
    }
}
```

`*.stats.tsv` 中，`payload_bits` 是正文有效位数，`compressed_bytes` 是包含文件头和填充位的完整文件大小，`encode_ms` 与 `decode_ms` 分别记录压缩和解压耗时，`roundtrip_ok` 表示逐字节还原是否通过。`*.codes.tsv` 记录字节值、频数和码字。要覆盖两个规模下的偏斜、均匀和模拟日志三类输入，运行以下完整基准：

```powershell
python -m unittest discover -s tests -v
python benchmark.py --data student_data/04_huffman --runs 3 --out work/benchmark.tsv
```

基准程序依次测试课件配套的 8 字节样例，以及 1 MiB、5 MiB 各三类输入。每个文件、每种模式跑 3 轮，每轮交替安排两种模式的先后顺序。两种编码模式均用逐位解码，以复现原实验。每次编码和解码分别在新进程中计时，计入文件 I/O 与码表处理，逐字节比较在计时区间外完成。表中各项取三轮中位数。预处理时间包含第一次扫描、建树与生成码表，已计入编码总时间。峰值内存是整个进程的峰值工作集或驻留集，包含解释器。

本次环境为 Windows（10.0.26300）、AMD Ryzen 7 4800H、Python 3.12.16。下表为实测的完整压缩文件大小，单位为字节。每个单元格中的两个值依次对应树路径版和规范版。

| 输入规模 | 偏斜字节 | 均匀字节 | 模拟日志 |
|---|---:|---:|---:|
| 1 MiB | 328,771 / 328,760 | 1,049,367 / 1,049,111 | 677,264 / 677,220 |
| 5 MiB | 1,644,216 / 1,644,205 | 5,243,671 / 5,243,415 | 3,386,132 / 3,386,088 |

均匀数据在两种规模下都是每字节编码为 8 位，完整文件因文件头而变大。偏斜分布的高频字节能使用短码，5 MiB 输入压缩后约为原大小的 31.4%。规范化在六个正式输入上都缩小了文件头，实测耗时随文件和模式波动。完整位数、实际大小、预处理/压缩/解压耗时、内存及校验结果见 [实验统计表](results/benchmark.tsv)。

## 项目文件

| 路径 | 用途 |
|---|---|
| [huffman.py](huffman.py)、[main.py](main.py) | 编解码核心与命令行入口 |
| [benchmark.py](benchmark.py)、[tests/](tests/) | 实验复现、样例回归、独立最小堆最优代价核验 |
| [student_data/04_huffman/](student_data/04_huffman/) | 课程提供的原始输入 |
| [results/](results/) | 双版本样例输出、编码方式对比和解码器配对实验 |
| [实验报告 PDF](reports/Huffman课程实验报告.pdf)、[可编辑报告](reports/Huffman课程实验报告.md) | 算法、正确性、复杂度、实验和局限；成员信息按实际分工填写 |
| [演示视频](demo/演示视频.mp4) | 小样例运行、无损验证与正式实验结果 |
