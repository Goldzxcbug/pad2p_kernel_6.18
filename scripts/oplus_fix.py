#!/usr/bin/env python3
"""oplus_fix.py <dir>：一加自有驱动（位于 out/oplus 的副本）的 6.6 -> 6.18 适配修复，
按文件名匹配该副本内任意位置的对应文件。具备幂等性。"""

import os
import re
import sys

# (文件名, 旧文本, 新文本)
EDITS = [
    # 6.11 起 platform_driver.remove 返回 void
    ("bootloader_log.c",
     "static int __exit bootloader_log_remove(struct platform_device *pdev)\n{\n\treturn -EBUSY;\n}",
     "static void bootloader_log_remove(struct platform_device *pdev)\n{\n}"),
    # 按一加源码树路径（drivers/soc/oplus/...）引用的内核私有 procfs 头文件；实际未使用其中符号
    # （proc_create_data 与 pde_data 均属公共接口）
    ("device_info.c", '#include "../../../../fs/proc/internal.h"\n', ""),
    # oplus_uprobe 通过按名查地址的方式调用 uprobe_register/uprobe_unregister。6.12+ 中
    # uprobe_register 新增 ref_ctr_offset 并返回 struct uprobe，注销时须先传给 uprobe_unregister_nosync()
    # 再调用 uprobe_unregister_sync() 后才可释放 consumer：沿用旧 3 参签名会传错参数。
    # 改为在每个 oplus_uprobe 内保存其 struct uprobe。
    ("oplus_uprobe.c",
     "\tstruct uprobe_consumer  consumer;\n",
     "\tstruct uprobe_consumer  consumer;\n\tstruct uprobe          *k618_up;\t/* 6.12+: what uprobe_register returned */\n"),
    ("oplus_uprobe.c",
     "typedef int (*uprobe_register_t)(struct inode *, loff_t, struct uprobe_consumer *);\n"
     "typedef void (*uprobe_unregister_t)(struct inode *, loff_t , struct uprobe_consumer *);\n",
     "typedef struct uprobe *(*uprobe_register_t)(struct inode *, loff_t, loff_t, struct uprobe_consumer *);\n"
     "typedef void (*uprobe_unregister_t)(struct uprobe *, struct uprobe_consumer *);\t/* _nosync */\n"),
    ("oplus_uprobe.c",
     "\tint ret = 0;\n\n\tret = uprobe_register_funcptr(inode, offset, consumer);\n\n\treturn ret;\n}\n",
     "\tstruct oplus_uprobe *ou = container_of(consumer, struct oplus_uprobe, consumer);\n"
     "\tstruct uprobe *up = uprobe_register_funcptr(inode, offset, 0, consumer);\n\n"
     "\tif (IS_ERR(up))\n\t\treturn PTR_ERR(up);\n\tou->k618_up = up;\n\treturn 0;\n}\n"),
    ("oplus_uprobe.c",
     "{\n\tuprobe_unregister_funcptr(inode, offset, consumer);\n}\n",
     "{\n\tstruct oplus_uprobe *ou = container_of(consumer, struct oplus_uprobe, consumer);\n"
     "\tstatic void (*k618_sync)(void);\n\n"
     "\tif (!ou->k618_up)\n\t\treturn;\n"
     "\tuprobe_unregister_funcptr(ou->k618_up, consumer);\n\tou->k618_up = NULL;\n"
     "\tif (!k618_sync) {\n\t\tstruct kprobe kp = { .symbol_name = \"uprobe_unregister_sync\" };\n\n"
     "\t\tif (!register_kprobe(&kp)) {\n\t\t\tk618_sync = (void (*)(void))kp.addr;\n\t\t\tunregister_kprobe(&kp);\n\t\t}\n\t}\n"
     "\tif (k618_sync)\n\t\tk618_sync();\n}\n"),
    # exit_mm_optimize 复制了 memcontrol.c 的私有 memcg_vmstats_percpu（6.6 布局）以读取 memcg 的
    # LRU 大小：6.18 中该布局已变（且 MEM_CGROUP_NTARGETS 已移除）。改为按一加此前注释掉的实现读取
    # 公开的 per-node 计数（本机仅单个内存节点）；6.12 起 try_to_free_mem_cgroup_pages 需传入
    # swappiness 指针（NULL 表示沿用 memcg 默认）。
    ("exit_mm_optimize.c",
     "/*\n * FIXME : memcg->vmstats_percpu pointer",
     "#if 0\t/* op13: 6.6's private memcg layout, not 6.18's (scripts/oplus_fix.py) */\n"
     "/*\n * FIXME : memcg->vmstats_percpu pointer"),
    ("exit_mm_optimize.c",
     "\tunsigned long\t\ttargets[MEM_CGROUP_NTARGETS];\n} ____cacheline_aligned;\n",
     "\tunsigned long\t\ttargets[MEM_CGROUP_NTARGETS];\n} ____cacheline_aligned;\n#endif\n"),
    ("exit_mm_optimize.c",
     "\tint idx = LRU_BASE + stat_item;\n\tlong x = 0;\n\tint cpu;\n\n"
     "\tfor_each_possible_cpu(cpu)\n\t\tx += per_cpu(memcg->vmstats_percpu->state[idx], cpu);\n"
     "#ifdef CONFIG_SMP\n\tif (x < 0)\n\t\tx = 0;\n#endif\n\treturn x;\n",
     "\tstruct mem_cgroup_per_node *mz = memcg ? memcg->nodeinfo[0] : NULL;\n"
     "\tunsigned long nr = 0;\n\tint zid;\n\n\tif (!mz)\n\t\treturn 0;\t/* op13: public per-node LRU sizes */\n"
     "\tfor (zid = 0; zid < MAX_NR_ZONES; zid++)\n\t\tnr += READ_ONCE(mz->lru_zone_size[zid][stat_item]);\n"
     "\treturn nr;\n"),
    ("exit_mm_optimize.c",
     "try_to_free_mem_cgroup_pages(memcg, batch, gfp_mask, reclaim_options);",
     "try_to_free_mem_cgroup_pages(memcg, batch, gfp_mask, reclaim_options, NULL);"),
    # HybridSwap zram：6.10+ 块设备限制与特性改为传给 blk_alloc_disk()（与内核 zram 一致）；
    # blk_queue_* 设置函数与 QUEUE_FLAG_NONROT/SYNCHRONOUS 均已移除
    ("zram_drv.c",
     '\tzram->disk = blk_alloc_disk(NUMA_NO_NODE);\n\tif (!zram->disk) {\n\t\tpr_err("Error allocating disk structure for device %d\\n",\n\t\t\tdevice_id);\n\t\tret = -ENOMEM;\n',
     '\t{\t/* op13: 6.10+ block limits and features, as the kernel\'s own zram (scripts/oplus_fix.py) */\n\t\tstruct queue_limits lim = {\n\t\t\t.logical_block_size\t= ZRAM_LOGICAL_BLOCK_SIZE,\n\t\t\t.physical_block_size\t= PAGE_SIZE,\n\t\t\t.io_min\t\t\t= PAGE_SIZE,\n\t\t\t.io_opt\t\t\t= PAGE_SIZE,\n\t\t\t.discard_granularity\t= PAGE_SIZE,\n\t\t\t.max_hw_discard_sectors\t= UINT_MAX,\n#if ZRAM_LOGICAL_BLOCK_SIZE == PAGE_SIZE\n\t\t\t.max_write_zeroes_sectors = UINT_MAX,\n#endif\n\t\t\t.features\t\t= BLK_FEAT_STABLE_WRITES | BLK_FEAT_SYNCHRONOUS,\n\t\t};\n\n\t\tzram->disk = blk_alloc_disk(&lim, NUMA_NO_NODE);\n\t}\n\tif (IS_ERR(zram->disk)) {\n\t\tpr_err("Error allocating disk structure for device %d\\n",\n\t\t\tdevice_id);\n\t\tret = PTR_ERR(zram->disk);\n'),
    ("zram_drv.c",
     "\t/* zram devices sort of resembles non-rotational disks */\n\tblk_queue_flag_set(QUEUE_FLAG_NONROT, zram->disk->queue);\n\tblk_queue_flag_set(QUEUE_FLAG_SYNCHRONOUS, zram->disk->queue);\n\n\t/*\n\t * To ensure that we always get PAGE_SIZE aligned\n\t * and n*PAGE_SIZED sized I/O requests.\n\t */\n\tblk_queue_physical_block_size(zram->disk->queue, PAGE_SIZE);\n\tblk_queue_logical_block_size(zram->disk->queue,\n\t\t\t\t\tZRAM_LOGICAL_BLOCK_SIZE);\n\tblk_queue_io_min(zram->disk->queue, PAGE_SIZE);\n\tblk_queue_io_opt(zram->disk->queue, PAGE_SIZE);\n\tzram->disk->queue->limits.discard_granularity = PAGE_SIZE;\n\tblk_queue_max_discard_sectors(zram->disk->queue, UINT_MAX);\n\n\t/*\n\t * zram_bio_discard() will clear all logical blocks if logical block\n\t * size is identical with physical block size(PAGE_SIZE). But if it is\n\t * different, we will skip discarding some parts of logical blocks in\n\t * the part of the request range which isn't aligned to physical block\n\t * size.  So we can't ensure that all discarded logical blocks are\n\t * zeroed.\n\t */\n\tif (ZRAM_LOGICAL_BLOCK_SIZE == PAGE_SIZE)\n\t\tblk_queue_max_write_zeroes_sectors(zram->disk->queue, UINT_MAX);\n\n\tblk_queue_flag_set(QUEUE_FLAG_STABLE_WRITES, zram->disk->queue);\n",
     '\t/* op13: non-rotational is the default, the rest is in lim above (blk_alloc_disk) */\n'),
    # HybridSwap zram 改用内核自带 zsmalloc，不再使用一加 6.6 副本（oplus_bsp_zsmalloc 仅是将 6.6
    # mm/zsmalloc.c 函数重命名为 *_oplus）：6.18 通过页类型识别 zsmalloc 页并借助内核 zsmalloc 的
    # movable 操作迁移（compaction/CMA，6.17），独立模块副本无法接入——且副本已无法编译（page->index、
    # __ClearPageMovable 已移除）。此处沿用一加函数名映射到内核 zsmalloc，并将 6.16 移除的
    # zs_map_object/zs_unmap_object 改为与内核 zram 一致的 zs_obj_read_begin/end（跨页对象复用压缩流
    # 缓冲区）与 zs_obj_write。scripts/vendor_kbuild.py 会将 oplus_bsp_zsmalloc 移出构建。
    ("hybridswap_zram/zram_drv.h", '#include "../thp_zsmalloc/zsmalloc.h"\n',
     "/* op13: the kernel's zsmalloc under OnePlus' names (scripts/oplus_fix.py) */\n"
     "#include <linux/zsmalloc.h>\n"
     "#define zs_create_pool_oplus\t\tzs_create_pool\n#define zs_destroy_pool_oplus\t\tzs_destroy_pool\n"
     "#define zs_free_oplus\t\t\tzs_free\n#define zs_huge_class_size_oplus\tzs_huge_class_size\n"
     "#define zs_get_total_pages_oplus\tzs_get_total_pages\n#define zs_compact_oplus\t\tzs_compact\n"
     "#define zs_lookup_class_index_oplus\tzs_lookup_class_index\n#define zs_pool_stats_oplus\t\tzs_pool_stats\n"
     "static inline unsigned long zs_malloc_oplus(struct zs_pool *pool, size_t size, gfp_t gfp)\n"
     "{\n\treturn zs_malloc(pool, size, gfp, NUMA_NO_NODE);\n}\n"),
    ("hybridswap/internal.h", '#include "thp_zsmalloc/zsmalloc.h"\n',
     "#include <linux/zsmalloc.h>\t/* op13: the kernel's (scripts/oplus_fix.py) */\n"),
    # 读取对象：不可压缩对象（PAGE_SIZE）独占整页绝不跨页（zram 的 read_incompressible_page 也不传
    # 缓冲区）；压缩对象可能跨页，借用解压过程未使用的流缓冲区
    ("hybridswap_zram/zram_drv.c",
     "\tsrc = zs_map_object_oplus(zram->mem_pool, handle, ZS_MM_RO);\n\tif (size == PAGE_SIZE) {\n"
     "\t\tdst = kmap_atomic(page);\n\t\tmemcpy(dst, src, PAGE_SIZE);\n\t\tkunmap_atomic(dst);\n\t\tret = 0;\n"
     "\t} else {\n\t\tdst = kmap_atomic(page);\n\t\tret = zcomp_decompress(zstrm, src, size, dst);\n"
     "\t\tkunmap_atomic(dst);\n\t\tzcomp_stream_put(zram->comps[prio]);\n\t}\n"
     "\tzs_unmap_object_oplus(zram->mem_pool, handle);\n\treturn ret;\n",
     "\t/* op13: zs_obj_read_begin/end (6.16+), as the kernel's zram (scripts/oplus_fix.py) */\n"
     "\tsrc = zs_obj_read_begin(zram->mem_pool, handle, size == PAGE_SIZE ? NULL : zstrm->buffer);\n"
     "\tif (size == PAGE_SIZE) {\n"
     "\t\tdst = kmap_atomic(page);\n\t\tmemcpy(dst, src, PAGE_SIZE);\n\t\tkunmap_atomic(dst);\n\t\tret = 0;\n"
     "\t\tzs_obj_read_end(zram->mem_pool, handle, src);\n"
     "\t} else {\n\t\tdst = kmap_atomic(page);\n\t\tret = zcomp_decompress(zstrm, src, size, dst);\n"
     "\t\tkunmap_atomic(dst);\n\t\tzs_obj_read_end(zram->mem_pool, handle, src);\n"
     "\t\tzcomp_stream_put(zram->comps[prio]);\n\t}\n\treturn ret;\n"),
    # 写入对象：对压缩缓冲区或原始页直接调用 zs_obj_write()
    ("hybridswap_zram/zram_drv.c",
     "\tdst = zs_map_object_oplus(zram->mem_pool, handle, ZS_MM_WO);\n\n\tsrc = zstrm->buffer;\n"
     "\tif (comp_len == PAGE_SIZE)\n\t\tsrc = kmap_atomic(page);\n\tmemcpy(dst, src, comp_len);\n"
     "\tif (comp_len == PAGE_SIZE)\n\t\tkunmap_atomic(src);\n\n"
     "\tzcomp_stream_put(zram->comps[ZRAM_PRIMARY_COMP]);\n\tzs_unmap_object_oplus(zram->mem_pool, handle);\n",
     "\t/* op13: zs_obj_write (6.16+), as the kernel's zram (scripts/oplus_fix.py) */\n\tsrc = zstrm->buffer;\n"
     "\tif (comp_len == PAGE_SIZE)\n\t\tsrc = kmap_local_page(page);\n"
     "\tzs_obj_write(zram->mem_pool, handle, src, comp_len);\n"
     "\tif (comp_len == PAGE_SIZE)\n\t\tkunmap_local(src);\n\n"
     "\tzcomp_stream_put(zram->comps[ZRAM_PRIMARY_COMP]);\n"),
    ("hybridswap_zram/zram_drv.c", "\tvoid *src, *dst, *mem;\n", "\tvoid *src, *mem;\t/* op13 */\n"),
    ("hybridswap_zram/zram_drv.c",
     "\tdst = zs_map_object_oplus(zram->mem_pool, handle_new, ZS_MM_WO);\n"
     "\tmemcpy(dst, zstrm->buffer, comp_len_new);\n\tzcomp_stream_put(zram->comps[prio]);\n\n"
     "\tzs_unmap_object_oplus(zram->mem_pool, handle_new);\n",
     "\tzs_obj_write(zram->mem_pool, handle_new, zstrm->buffer, comp_len_new);\t/* op13: 6.16+ */\n"
     "\tzcomp_stream_put(zram->comps[prio]);\n"),
    ("hybridswap_zram/zram_drv.c", "\tu32 num_recomps = 0;\n\tvoid *src, *dst;\n",
     "\tu32 num_recomps = 0;\n\tvoid *src;\t/* op13 */\n"),
    # HybridSwap 将对象从 extent 移回 zram：先从 extent 页聚拢到流缓冲区再写入；
    # zs_malloc() 失败返回错误码而非 0（一加原判断会让失败返回值被误当有效 handle）
    ("hybridswap/hybridswap.c", "\tint size, i;\n\tu8 *dst = NULL;\n",
     "\tint size, i;\n\tstruct zcomp_strm *zstrm;\t/* op13 */\n"),
    ("hybridswap/hybridswap.c",
     "\tif (!handle) {\n\t\tlog_err(\"alloc handle failed, size = %d\\n\", size);\n\t\treturn -ENOMEM;\n\t}\n"
     "\tdst = zs_map_object_oplus(zram->mem_pool, handle, ZS_MM_WO);\n"
     "\tcopy_from_pages(dst, io_ext->pages, eswpentry, size);\n\tzs_unmap_object_oplus(zram->mem_pool, handle);\n",
     "\tif (IS_ERR_VALUE(handle)) {\t/* op13: an error value, not 0 */\n"
     "\t\tlog_err(\"alloc handle failed, size = %d\\n\", size);\n\t\treturn -ENOMEM;\n\t}\n"
     "\t/* op13: zs_obj_write (6.16+), through a stream's buffer (scripts/oplus_fix.py) */\n"
     "\tzstrm = zcomp_stream_get(zram->comps[ZRAM_PRIMARY_COMP]);\n"
     "\tcopy_from_pages(zstrm->buffer, io_ext->pages, eswpentry, size);\n"
     "\tzs_obj_write(zram->mem_pool, handle, zstrm->buffer, size);\n"
     "\tzcomp_stream_put(zram->comps[ZRAM_PRIMARY_COMP]);\n"),
    # ……以及对象写出到 extent：按 zram 读取方式读出
    ("hybridswap/hybridswap.c", "\tunsigned long handle;\n\tint size;\n\tu8 *src = NULL;\n",
     "\tunsigned long handle;\n\tint size;\n\tu8 *src = NULL;\n\tstruct zcomp_strm *zstrm;\t/* op13 */\n"),
    ("hybridswap/hybridswap.c",
     "\tsrc = zs_map_object_oplus(zram->mem_pool, handle, ZS_MM_RO);\n"
     "\tcopy_to_pages(src, io_ext->pages, ext_off, size);\n\tzs_unmap_object_oplus(zram->mem_pool, handle);\n",
     "\t/* op13: zs_obj_read_begin/end (6.16+), a stream's buffer for an object across two pages */\n"
     "\tzstrm = zcomp_stream_get(zram->comps[ZRAM_PRIMARY_COMP]);\n"
     "\tsrc = zs_obj_read_begin(zram->mem_pool, handle, zstrm->buffer);\n"
     "\tcopy_to_pages(src, io_ext->pages, ext_off, size);\n\tzs_obj_read_end(zram->mem_pool, handle, src);\n"
     "\tzcomp_stream_put(zram->comps[ZRAM_PRIMARY_COMP]);\n"),
    # HybridSwap 的 hybridmain.c：与 exit_mm_optimize 同样复制了 6.6 memcg_vmstats_percpu（用于
    # memcg_page_state_local 读取 swap 用量），改为调用已导出的 memcg_page_state()；
    # 另 6.6 的 android_vh_alloc_pages_slowpath(gfp, order, alloc_start) 在 6.18 拆分为 _start/_end，
    # 其中 _end 在原触发点（got_pg）以相同 gfp/order/start 触发，加一层适配回调
    ("hybridmain.c",
     "/*\n * FIXME : memcg->vmstats_percpu pointer",
     "#if 0\t/* op13: 6.6's private memcg layout, not 6.18's (scripts/oplus_fix.py) */\n"
     "/*\n * FIXME : memcg->vmstats_percpu pointer"),
    ("hybridmain.c",
     "\tunsigned long\t\ttargets[MEM_CGROUP_NTARGETS];\n} ____cacheline_aligned;\n",
     "\tunsigned long\t\ttargets[MEM_CGROUP_NTARGETS];\n} ____cacheline_aligned;\n#endif\n"),
    ("hybridmain.c",
     "\tlong x = 0;\n\tint cpu;\n\n\tfor_each_possible_cpu(cpu)\n\t\tx += per_cpu(memcg->vmstats_percpu->state[idx], cpu);\n"
     "#ifdef CONFIG_SMP\n\tif (x < 0)\n\t\tx = 0;\n#endif\n\treturn x;\n",
     "\treturn memcg_page_state(memcg, idx);\t/* op13: exported in 6.18 */\n"),
    ("hybridmain.c",
     "struct hybridswapd_operations *hybridswapd_ops;\n",
     "struct hybridswapd_operations *hybridswapd_ops;\n\n"
     "/* op13: 6.18's android_vh_alloc_pages_slowpath_end, called where 6.6's _slowpath hook was */\n"
     "static void k618_slowpath_end(void *data, gfp_t *gfp_mask, unsigned int order,\n"
     "\t\tunsigned long alloc_start, u64 stime, unsigned long did_some_progress,\n"
     "\t\tunsigned long pages_reclaimed, int retry_loop_count)\n{\n"
     "\tif (hybridswapd_ops && hybridswapd_ops->vh_alloc_pages_slowpath)\n"
     "\t\thybridswapd_ops->vh_alloc_pages_slowpath(data, *gfp_mask, order, alloc_start);\n}\n"),
    ("hybridmain.c",
     "register_trace_android_vh_alloc_pages_slowpath(hybridswapd_ops->vh_alloc_pages_slowpath, NULL)",
     "register_trace_android_vh_alloc_pages_slowpath_end(k618_slowpath_end, NULL)"),
    # mm_osvelte 的 ashmem 统计（sys-ashmem.c）直接读取 C 版 ashmem 的 struct ashmem_area；
    # 6.18 改用 Rust ashmem 驱动，其内部仅可通过需持互斥锁的访问器读取，而此处遍历处于原子上下文
    # （GFP_ATOMIC）的 fd 迭代中。移除该子项，不影响 mm_osvelte 其余功能（内存跟踪、低内存调试、dma-buf 统计）
    ("Makefile",
     "oplus_bsp_mm_osvelte-$(CONFIG_ASHMEM) += sys-ashmem.o\n",
     "# op13: sys-ashmem.o left out (scripts/oplus_fix.py)\n"),
    ("sys-memstat.c",
     "\tdir_entry = mtrack_procs[MTRACK_ASHMEM];\n\tif (dir_entry)\n\t\tcreate_ashmem_procfs(dir_entry);\n",
     "\t/* op13: no ashmem statistics on 6.18's Rust ashmem (scripts/oplus_fix.py) */\n"),
    # ……其它路径亦然：6.18 Rust ashmem 导出 is_ashmem_file()，导致 lowmem-dbg.c（低内存时的 iter_ashmem）
    # 与 proc-memstat.c 将 Rust 对象的 file->private_data 误当 C 的 struct ashmem_area 并解引用其
    # file/size 引发 panic。访问器需持互斥锁而此处位于 iterate_fd() 自旋锁内，故对 mm_osvelte 恒返回 false
    # （Shaosu，JlANBA/op13_kernel_6.18 3fe9816）
    ("mm_osvelte/memstat.h",
     "extern inline int is_ashmem_file(struct file *file);\n"
     "#ifndef CONFIG_ASHMEM\n"
     "static inline int is_ashmem_file(struct file *file)\n"
     "{\n"
     "\treturn false;\n"
     "}\n"
     "#endif /* CONFIG_ASHMEM */\n",
     "/* op13: 6.18's ashmem is Rust, its private_data no struct ashmem_area (scripts/oplus_fix.py) */\n"
     "static inline int is_ashmem_file(struct file *file)\n"
     "{\n"
     "\treturn false;\n"
     "}\n"),
    # 6.12 ACK 在 android_vh_do_futex 首位新增 futex 用户地址参数；该回调未使用
    ("futex.c",
     "static void android_vh_do_futex_handler(void *unused, int cmd,",
     "static void android_vh_do_futex_handler(void *unused, u32 __user *uaddr, int cmd,"),
    # binder_watcher：内核 binder_alloc.h 现已自带 binder_alloc_buffer_size()，且映射起始地址在 6.12
    # 更名为 alloc->vm_start：将模块自有函数改名并更新字段
    ("binder_watcher.c", "binder_alloc_buffer_size(", "oplus_binder_alloc_buffer_size("),
    ("binder_watcher.c", "return alloc->buffer + alloc->buffer_size - buffer->user_data;",
     "return alloc->vm_start + alloc->buffer_size - buffer->user_data;"),
    # 指纹驱动的 wake_lock 兼容层：6.18 移除 wakeup_source_add/remove，仅允许注册式 wakeup_source：
    # 改为持有 wakeup_source 指针
    ("wakelock.h",
     'struct wake_lock {\n    struct wakeup_source ws;\n};',
     'struct wake_lock {\n    struct wakeup_source *ws;\t/* op13: registered (6.18) */\n};'),
    ("wakelock.h",
     '    if (lock) {\n        memset(&lock->ws, 0, sizeof(lock->ws));\n        lock->ws.name = name;\n    }\n    wakeup_source_add(&lock->ws);\n}',
     '    if (lock)\n        lock->ws = wakeup_source_register(NULL, name);\t/* op13: 6.18 */\n}'),
    ("wakelock.h",
     '    wakeup_source_remove(&lock->ws);\n    if (!lock) {\n        return;\n    }\n    __pm_relax(&lock->ws);\n}',
     '    if (!lock || !lock->ws) {\n        return;\n    }\n    __pm_relax(lock->ws);\n    wakeup_source_unregister(lock->ws);\t/* op13 */\n    lock->ws = NULL;\n}'),
    ("wakelock.h",
     '__pm_stay_awake(&lock->ws);',
     '__pm_stay_awake(lock->ws);'),
    ("wakelock.h",
     '__pm_wakeup_event(&lock->ws, jiffies_to_msecs(timeout));',
     '__pm_wakeup_event(lock->ws, jiffies_to_msecs(timeout));'),
    ("wakelock.h",
     '    __pm_relax(&lock->ws);\n}\n\nstatic inline int wake_lock_active',
     '    __pm_relax(lock->ws);\n}\n\nstatic inline int wake_lock_active'),
    ("wakelock.h",
     'return lock->ws.active;',
     'return lock->ws && lock->ws->active;'),
    ("oplus_uprobe.c",
     "static struct kprobe uprobe_unregister_kp = {\n\t.symbol_name = \"uprobe_unregister\"\n};",
     "static struct kprobe uprobe_unregister_kp = {\n\t.symbol_name = \"uprobe_unregister_nosync\"\n};"),
    # sched_assist：其手写的 set_next_entity() 声明与 6.18 冲突（sched.h 新增第三参 first，
    # 在 pick_next_task_fair() 将实体设为当前任务时为 true）
    ("sa_fair.c",
     "extern void set_next_entity(struct cfs_rq *cfs_rq, struct sched_entity *se);\n", ""),
    # 6.18 的 android_rvh_replace_next_task_fair 签名为 (rq, &p, prev)：pick_next_task_fair() 自行将
    # 选出的任务及其 sched_entity 设为当前（set_next_entity()）。WALT 持有该 hook 并按一加 6.12 移植的
    # 签名（rq, p, repick, prev）调用 sched_assist 回调；而 OnePlus 13（6.6）回调仍接收 se 与 simple
    # 并自行设置实体。用 WALT 的 5 参调用 7 参回调会破坏 WALT 栈（test-62："stack-protector: Kernel
    # stack is corrupted in: walt_cfs_replace_next_task_fair"）：此处将回调及 UX/DDL/locking 选核逻辑
    # 统一改为一加 6.12 参数签名
    ("sa_fair.c",
     "void android_rvh_replace_next_task_fair_handler(void *unused,\n"
     "\t\tstruct rq *rq, struct task_struct **p, struct sched_entity **se, bool *repick, bool simple, struct task_struct *prev)\n"
     "{\n"
     "\toplus_replace_next_task_fair(rq, p, se, repick, simple);\n"
     "#ifdef CONFIG_LOCKING_PROTECT\n"
     "\tif (*repick != true)\n"
     "\t\tLOCKING_CALL_OP(replace_next_task_fair, rq, p, se, repick, simple);\n"
     "#endif\n"
     "\n"
     "#if IS_ENABLED(CONFIG_OPLUS_FEATURE_SCHED_DDL)\n"
     "\tif (*repick != true && global_sched_ddl_enabled)\n"
     "\t\toplus_replace_next_task_ddl(rq, p, se, repick, simple);\n"
     "#endif\n"
     "\n"
     "\t/*\n"
     "\t* NOTE:\n"
     "\t* Because the following code is not merged in kernel-5.15,\n"
     "\t* set_next_entity() will no longer be called to remove the\n"
     "\t* task from the red-black tree when pick_next_task_fair(),\n"
     "\t* so we remove the picked task here.\n"
     "\t*\n"
     "\t* https://android-review.googlesource.com/c/kernel/common/+/1667002\n"
     "\t*/\n"
     "\tif (simple && true == *repick) {\n"
     "\t\tfor_each_sched_entity((*se)) {\n"
     "\t\t\tstruct cfs_rq *cfs_rq = cfs_rq_of(*se);\n"
     "\t\t\tset_next_entity(cfs_rq, *se);\n"
     "\t\t}\n"
     "\t}\n"
     "}\n",
     "/* op13: 6.18's hook, OnePlus' 6.12 arguments (scripts/oplus_fix.py) */\n"
     "void android_rvh_replace_next_task_fair_handler(void *unused,\n"
     "\t\tstruct rq *rq, struct task_struct **p, bool *repick, struct task_struct *prev)\n"
     "{\n"
     "\tstruct task_struct *k618_picked = *p;\n\n"
     "\toplus_replace_next_task_fair(rq, p, repick);\n"
     "#ifdef CONFIG_LOCKING_PROTECT\n"
     "\tif (*repick != true)\n"
     "\t\tLOCKING_CALL_OP(replace_next_task_fair, rq, p, repick);\n"
     "#endif\n"
     "\n"
     "#if IS_ENABLED(CONFIG_OPLUS_FEATURE_SCHED_DDL)\n"
     "\tif (*repick != true && global_sched_ddl_enabled)\n"
     "\t\toplus_replace_next_task_ddl(rq, p, repick);\n"
     "#endif\n"
     "\t/* the picked task's entities: pick_next_task_fair() sets them next */\n"
     "\n"
     "\t/*\n"
     "\t * op13: 6.12+ keeps a task that slept queued until its lag is spent (EEVDF's delayed\n"
     "\t * dequeue). The OnePlus 13's (6.6) UX, DDL and locking lists know nothing of it: a pick of\n"
     "\t * such a task ran a sleeping task, and its next dequeue was a second one (test-63: WALT's\n"
     "\t * \"double dequeue detected\", walt.c). The kernel's own pick stands then.\n"
     "\t */\n"
     "\tif (*p && *p != k618_picked && (*p)->se.sched_delayed) {\n"
     "\t\t*p = k618_picked;\n"
     "\t\t*repick = false;\n"
     "\t}\n"
     "}\n"),
    # （兼容旧版 oplus_fix.py 已改过 set_next_entity() 第三参数的源码树）
    ("sa_fair.c",
     "void android_rvh_replace_next_task_fair_handler(void *unused,\n"
     "\t\tstruct rq *rq, struct task_struct **p, struct sched_entity **se, bool *repick, bool simple, struct task_struct *prev)\n"
     "{\n"
     "\toplus_replace_next_task_fair(rq, p, se, repick, simple);\n"
     "#ifdef CONFIG_LOCKING_PROTECT\n"
     "\tif (*repick != true)\n"
     "\t\tLOCKING_CALL_OP(replace_next_task_fair, rq, p, se, repick, simple);\n"
     "#endif\n"
     "\n"
     "#if IS_ENABLED(CONFIG_OPLUS_FEATURE_SCHED_DDL)\n"
     "\tif (*repick != true && global_sched_ddl_enabled)\n"
     "\t\toplus_replace_next_task_ddl(rq, p, se, repick, simple);\n"
     "#endif\n"
     "\n"
     "\t/*\n"
     "\t* NOTE:\n"
     "\t* Because the following code is not merged in kernel-5.15,\n"
     "\t* set_next_entity() will no longer be called to remove the\n"
     "\t* task from the red-black tree when pick_next_task_fair(),\n"
     "\t* so we remove the picked task here.\n"
     "\t*\n"
     "\t* https://android-review.googlesource.com/c/kernel/common/+/1667002\n"
     "\t*/\n"
     "\tif (simple && true == *repick) {\n"
     "\t\tfor_each_sched_entity((*se)) {\n"
     "\t\t\tstruct cfs_rq *cfs_rq = cfs_rq_of(*se);\n"
     "\t\t\tset_next_entity(cfs_rq, *se, true);\n"
     "\t\t}\n"
     "\t}\n"
     "}\n",
     "/* op13: 6.18's hook, OnePlus' 6.12 arguments (scripts/oplus_fix.py) */\n"
     "void android_rvh_replace_next_task_fair_handler(void *unused,\n"
     "\t\tstruct rq *rq, struct task_struct **p, bool *repick, struct task_struct *prev)\n"
     "{\n"
     "\tstruct task_struct *k618_picked = *p;\n\n"
     "\toplus_replace_next_task_fair(rq, p, repick);\n"
     "#ifdef CONFIG_LOCKING_PROTECT\n"
     "\tif (*repick != true)\n"
     "\t\tLOCKING_CALL_OP(replace_next_task_fair, rq, p, repick);\n"
     "#endif\n"
     "\n"
     "#if IS_ENABLED(CONFIG_OPLUS_FEATURE_SCHED_DDL)\n"
     "\tif (*repick != true && global_sched_ddl_enabled)\n"
     "\t\toplus_replace_next_task_ddl(rq, p, repick);\n"
     "#endif\n"
     "\t/* the picked task's entities: pick_next_task_fair() sets them next */\n"
     "\n"
     "\t/*\n"
     "\t * op13: 6.12+ keeps a task that slept queued until its lag is spent (EEVDF's delayed\n"
     "\t * dequeue). The OnePlus 13's (6.6) UX, DDL and locking lists know nothing of it: a pick of\n"
     "\t * such a task ran a sleeping task, and its next dequeue was a second one (test-63: WALT's\n"
     "\t * \"double dequeue detected\", walt.c). The kernel's own pick stands then.\n"
     "\t */\n"
     "\tif (*p && *p != k618_picked && (*p)->se.sched_delayed) {\n"
     "\t\t*p = k618_picked;\n"
     "\t\t*repick = false;\n"
     "\t}\n"
     "}\n"),
    # （兼容更早版 oplus_fix.py（e80fb3f）已改写过的源码树：为其补上 sched_delayed 防护）
    ("sa_fair.c",
     "\t\tstruct rq *rq, struct task_struct **p, bool *repick, struct task_struct *prev)\n{\n"
     "\toplus_replace_next_task_fair(rq, p, repick);\n",
     "\t\tstruct rq *rq, struct task_struct **p, bool *repick, struct task_struct *prev)\n{\n"
     "\tstruct task_struct *k618_picked = *p;\n\n"
     "\toplus_replace_next_task_fair(rq, p, repick);\n"),
    ("sa_fair.c",
     "\t/* the picked task's entities: pick_next_task_fair() sets them next */\n}\n",
     "\t/* the picked task's entities: pick_next_task_fair() sets them next */\n"
     "\n"
     "\t/*\n"
     "\t * op13: 6.12+ keeps a task that slept queued until its lag is spent (EEVDF's delayed\n"
     "\t * dequeue). The OnePlus 13's (6.6) UX, DDL and locking lists know nothing of it: a pick of\n"
     "\t * such a task ran a sleeping task, and its next dequeue was a second one (test-63: WALT's\n"
     "\t * \"double dequeue detected\", walt.c). The kernel's own pick stands then.\n"
     "\t */\n"
     "\tif (*p && *p != k618_picked && (*p)->se.sched_delayed) {\n"
     "\t\t*p = k618_picked;\n"
     "\t\t*repick = false;\n"
     "\t}\n"
     "}\n"),
    # 为 OnePlus 13（6.6）调度组补齐 6.12+ EEVDF 延迟出队（delayed dequeue）检查：在相同位置引入一加
    # 6.12 移植（OnePlus 15 源码树）的判断。已延迟出队的任务实际已经睡眠，不可作为 UX、DDL 或负载均衡
    # 候选；缺少检查会导致 OnePlus 13 队列选中睡眠任务运行（test-63：下次出队触发 WALT "double dequeue detected"）
    ("sched/sched_assist/sa_common.c",
     "\t} else if (task_on_rq_queued(t)) {\n",
     "\t} else if (task_on_rq_queued(t) && !t->se.sched_delayed) {\t/* op13: 6.12+ (OnePlus' 6.12 port) */\n"),
    ("sched/sched_assist/sa_common.c",
     "static void enqueue_ux_thread(struct rq *rq, struct task_struct *p)\n",
     "static void enqueue_ux_thread(struct rq *rq, struct task_struct *p, int flags)\t/* op13: 6.12's */\n"),
    ("sched/sched_assist/sa_common.c",
     "\tif (unlikely(!global_sched_assist_enabled))\n\t\treturn;\n\n\toplus_set_enqueue_time(p, rq->clock);\n",
     "\tif (unlikely(!global_sched_assist_enabled))\n\t\treturn;\n\n"
     "\t/* op13: a delayed task is enqueued again only by its wakeup (ENQUEUE_DELAYED; OnePlus' 6.12 port) */\n"
     "\tif (p->se.sched_delayed && !(flags & ENQUEUE_DELAYED))\n\t\treturn;\n\n"
     "\toplus_set_enqueue_time(p, rq->clock);\n"),
    ("sched/sched_assist/sa_common.c",
     "void queue_ux_thread(struct rq *rq, struct task_struct *p, int enqueue)\n{\n\tif (enqueue)\n\t\tenqueue_ux_thread(rq, p);\n",
     "void queue_ux_thread(struct rq *rq, struct task_struct *p, int enqueue, int flags)\t/* op13: 6.12's */\n{\n\tif (enqueue)\n\t\tenqueue_ux_thread(rq, p, flags);\n"),
    ("sched/sched_assist/sa_common.c", "\tqueue_ux_thread(rq, p, 1);\n", "\tqueue_ux_thread(rq, p, 1, flags);\n"),
    ("sched/sched_assist/sa_common.c", "\tqueue_ux_thread(rq, p, 0);\n", "\tqueue_ux_thread(rq, p, 0, flags);\n"),
    ("sched/sched_assist/sa_common.h",
     "void queue_ux_thread(struct rq *rq, struct task_struct *p, int enqueue);\n",
     "void queue_ux_thread(struct rq *rq, struct task_struct *p, int enqueue, int flags);\t/* op13: 6.12's */\n"),
    ("sched/sched_assist/sa_balance.c",
     "int can_migrate_task(struct task_struct *p, struct lb_env *env)\n{\n\t/*\n\t * del by oplus.\n\t * int can_migrate = 1;\n\t */\n\n\tlockdep_assert_rq_held(env->src_rq);\n",
     "int can_migrate_task(struct task_struct *p, struct lb_env *env)\n{\n\t/*\n\t * del by oplus.\n\t * int can_migrate = 1;\n\t */\n\n\tlockdep_assert_rq_held(env->src_rq);\n\n"
     "\tif (p->se.sched_delayed || task_is_blocked(p))\t/* op13: 6.12+/6.18 proxy-exec */\n\t\treturn 0;\n",
     "\tif (p->se.sched_delayed || task_is_blocked(p))"),
    ("sched/sched_assist/sa_balance.c",
     "\tif (p->se.sched_delayed)\t/* op13: 6.12+ (OnePlus' 6.12 port) */\n\t\treturn 0;\n",
     "\tif (p->se.sched_delayed || task_is_blocked(p))\t/* op13: 6.12+/6.18 proxy-exec */\n\t\treturn 0;\n"),
    ("sched/sched_assist/sa_balance.c",
     "\tif (READ_ONCE((tsk)->__state) != TASK_RUNNING)\n\t\treturn false;\n\n\treturn ((tsk->on_rq == TASK_ON_RQ_QUEUED) && !smp_load_acquire(&tsk->on_cpu));\n",
     "\tif (READ_ONCE((tsk)->__state) != TASK_RUNNING)\n\t\treturn false;\n\n"
     "\tif (tsk->se.sched_delayed || task_is_blocked(tsk))\t/* op13: 6.12+/6.18 proxy-exec */\n\t\treturn false;\n\n"
     "\treturn ((tsk->on_rq == TASK_ON_RQ_QUEUED) && !smp_load_acquire(&tsk->on_cpu));\n"),
    ("sched/sched_assist/sa_balance.c",
     "\tif (tsk->se.sched_delayed)\t/* op13: 6.12+ (OnePlus' 6.12 port) */\n\t\treturn false;\n",
     "\tif (tsk->se.sched_delayed || task_is_blocked(tsk))\t/* op13: 6.12+/6.18 proxy-exec */\n\t\treturn false;\n"),
    ("sched/sched_assist/sa_balance.c",
     "\t\tif (p == prime_pipeline_task)\n\t\t\tcontinue;\n\n\t\tpull_me = p;\n",
     "\t\tif (p == prime_pipeline_task)\n\t\t\tcontinue;\n\n"
     "\t\tif (p->se.sched_delayed || task_is_blocked(p))\t/* op13: 6.12+/6.18 proxy-exec */\n\t\t\tcontinue;\n\n"
     "\t\tpull_me = p;\n"),
    ("sched/sched_assist/sa_balance.c",
     "\t\tif (p->se.sched_delayed)\t/* op13: 6.12+ (OnePlus' 6.12 port) */\n\t\t\tcontinue;\n",
     "\t\tif (p->se.sched_delayed || task_is_blocked(p))\t/* op13: 6.12+/6.18 proxy-exec */\n\t\t\tcontinue;\n"),
    ("sched/sched_assist/sa_ddl.c",
     "\t} else if (task->se.on_rq && !task_on_cpu(rq, task)) {\n",
     "\t} else if (task->se.on_rq && !task_on_cpu(rq, task) && !task->se.sched_delayed) {\t/* op13: 6.12+ */\n"),
    ("sched/sched_assist/sa_ddl.c",
     "\t\tif (IS_ERR_OR_NULL(ots_p))\n\t\t\treturn;\n",
     "\t\tif (IS_ERR_OR_NULL(ots_p) || p->se.sched_delayed)\t/* op13: 6.12+ */\n\t\t\treturn;\n"),
    ("sched/sched_assist/sa_ddl.c",
     "\tif (!p || !oplus_get_task_ddl(p) || IS_ERR_OR_NULL(ots))\n\t\treturn;\n",
     "\tif (!p || !oplus_get_task_ddl(p) || IS_ERR_OR_NULL(ots)\n\t\t\t|| p->se.sched_delayed)\t/* op13: 6.12+ */\n\t\treturn;\n"),
    ("sched/sched_assist/sa_ddl.c",
     "\t\tots = __node_2_ots(node);\n\n\t\tif (IS_ERR_OR_NULL(ots)) {\n\t\t\tWARN_ON_ONCE(1);\n\t\t\tgoto out_leftmost;\n\t\t}\n",
     "\t\tots = __node_2_ots(node);\n\n\t\tif (IS_ERR_OR_NULL(ots)) {\n\t\t\tWARN_ON_ONCE(1);\n\t\t\tgoto out_leftmost;\n\t\t}\n\n"
     "\t\tif (ots->task && ots->task->se.sched_delayed)\t/* op13: 6.12+ */\n\t\t\tcontinue;\n",
     "if (ots->task && ots->task->se.sched_delayed)\n"),
    ("sa_fair.c",
     "void oplus_replace_next_task_fair(struct rq *rq, struct task_struct **p, struct sched_entity **se, bool *repick, bool simple)\n",
     "void oplus_replace_next_task_fair(struct rq *rq, struct task_struct **p, bool *repick)\t/* op13: 6.12's */\n"),
    ("sa_fair.c", "\t\t\t*p = candidate;\n\t\t\t*se = &candidate->se;\n", "\t\t\t*p = candidate;\t/* op13: its entity is the kernel's to set */\n"),
    ("sched/sched_assist/sa_fair.h",
     "void oplus_replace_next_task_fair(struct rq *rq, struct task_struct **p, struct sched_entity **se, bool *repick, bool simple);\n",
     "void oplus_replace_next_task_fair(struct rq *rq, struct task_struct **p, bool *repick);\t/* op13: 6.12's */\n"),
    ("sched/sched_assist/sa_fair.h",
     "void android_rvh_replace_next_task_fair_handler(void *unused, struct rq *rq, struct task_struct **p, struct sched_entity **se,\n"
     "\tbool *repick, bool simple, struct task_struct *prev);\n",
     "void android_rvh_replace_next_task_fair_handler(void *unused, struct rq *rq, struct task_struct **p,\n"
     "\tbool *repick, struct task_struct *prev);\t/* op13: 6.12's (WALT calls it) */\n"),
    ("sched/sched_assist/sa_ddl.c",
     "void oplus_replace_next_task_ddl(struct rq *rq, struct task_struct **p,\n\tstruct sched_entity **se, bool *repick, bool simple)\n",
     "void oplus_replace_next_task_ddl(struct rq *rq, struct task_struct **p,\n\tbool *repick)\t/* op13: 6.12's */\n"),
    ("sched/sched_assist/sa_ddl.c", "\t\t*p = ots->task;\n\t\t*se = &ots->task->se;\n", "\t\t*p = ots->task;\t/* op13: its entity is the kernel's to set */\n"),
    ("sched/sched_assist/sa_ddl.h",
     "void oplus_replace_next_task_ddl(struct rq *rq, struct task_struct **p,\n\tstruct sched_entity **se, bool *repick, bool simple);\n",
     "void oplus_replace_next_task_ddl(struct rq *rq, struct task_struct **p,\n\tbool *repick);\t/* op13: 6.12's */\n"),
    ("sched/sched_assist/sa_common.h",
     "\tvoid (*replace_next_task_fair)(struct rq *rq,\n\t\t\tstruct task_struct **p, struct sched_entity **se, bool *repick, bool simple);\n",
     "\tvoid (*replace_next_task_fair)(struct rq *rq,\n\t\t\tstruct task_struct **p, bool *repick);\t/* op13: 6.12's */\n"),
    ("synchronize/sched_assist_locking.c",
     "void replace_next_task_fair_locking(struct rq *rq, struct task_struct **p,\n\t\t\t\t\tstruct sched_entity **se, bool *repick, bool simple)\n",
     "void replace_next_task_fair_locking(struct rq *rq, struct task_struct **p,\n\t\t\t\t\tbool *repick)\t/* op13: 6.12's (scripts/oplus_fix.py) */\n"),
    ("synchronize/sched_assist_locking.c", "\tif (!rq || !p || !se)\n\t\treturn;\n", "\tif (!rq || !p)\t/* op13: no entity argument */\n\t\treturn;\n"),
    ("synchronize/sched_assist_locking.c", "\t\t\t*p = key_task;\n\t\t\t*se = key_se;\n", "\t\t\t*p = key_task;\t/* op13: its entity is the kernel's to set */\n"),
    # 6.12+（EEVDF 延迟出队）：已睡眠但暂留队列等待耗尽 lag 的实体不可运行；按一加 6.12 移植在此跳过
    ("synchronize/sched_assist_locking.c",
     "\t\tkey_se = &key_task->se;\n\n\t\tif (!test_task_is_fair(key_task) || !task_inlock(key_ots)\n",
     "\t\tkey_se = &key_task->se;\n\n"
     "\t\t/* op13: a delayed-dequeue entity is not runnable (6.12+; OnePlus' 6.12 port) */\n"
     "\t\tif (key_se->sched_delayed)\n\t\t\tcontinue;\n\n"
     "\t\tif (!test_task_is_fair(key_task) || !task_inlock(key_ots)\n"),
    # frame_boost：6.18 的 android_vh_binder_restore_priority 无 task 参数，由回复线程自身调用
    # （binder_transaction() 中 binder_restore_priority(thread) 之前）
    ("frame_group.c",
     "\tregister_trace_android_vh_binder_restore_priority(fbg_binder_restore_priority_hook, NULL);\n",
     "\tregister_trace_android_vh_binder_restore_priority(k618_fbg_binder_restore_priority_hook, NULL);\n"),
    ("frame_group.c",
     "\n/*\n * fbg_binder_restore_priority_hook - check if the binder thread",
     "\nstatic void fbg_binder_restore_priority_hook(void *unused, struct binder_transaction *t,\n"
     "\tstruct task_struct *task);\n\n"
     "/* op13: the 6.18 hook (scripts/oplus_fix.py) -- the task is the replying binder thread */\n"
     "static void k618_fbg_binder_restore_priority_hook(void *unused, struct binder_transaction *t)\n"
     "{\n\tfbg_binder_restore_priority_hook(unused, t, current);\n}\n"
     "\n/*\n * fbg_binder_restore_priority_hook - check if the binder thread"),
    # binder_strategy：同样适配 6.18 无 task 参数的 android_vh_binder_restore_priority（回复线程即 current）
    ("binder_sched.c",
     "\tregister_trace_android_vh_binder_restore_priority(\n\t\tandroid_vh_binder_restore_priority_handler, NULL);\n",
     "\tregister_trace_android_vh_binder_restore_priority(\n\t\tk618_binder_restore_priority_handler, NULL);\n"),
    ("binder_sched.c",
     "\nvoid register_binder_sched_vendor_hooks(void)\n{\n",
     "\n/* op13: the 6.18 hook (scripts/oplus_fix.py) -- the task is the replying binder thread */\n"
     "static void k618_binder_restore_priority_handler(void *unused, struct binder_transaction *t)\n"
     "{\n\tandroid_vh_binder_restore_priority_handler(unused, t, current);\n}\n"
     "\nvoid register_binder_sched_vendor_hooks(void)\n{\n"),
    # memleak_detect 的 slub 副本：6.18 的 mm/slab.h 已自带 slub_debug_orig_size()，且 slab 锁改为
    # slab->flags.f 上的 SL_locked（即 PG_locked），按 6.18 slub.c 方式加解锁（bit_spin_unlock 保证
    # 与同字段其它并发标志位安全共存）
    ("slub_track.c",
     "static inline bool slub_debug_orig_size(struct kmem_cache *s)\n{\n\treturn (kmem_cache_debug_flags(s, SLAB_STORE_USER) &&\n\t\t\t\t(s->flags & SLAB_KMALLOC));\n}\n",
     ""),
    ("slub_track.c",
     "\tbit_spin_lock(PG_locked, &page->flags);\n",
     "\tbit_spin_lock(SL_locked, &slab->flags.f);\t/* op13: as 6.18's slub.c */\n"),
    ("slub_track.c",
     "\t__bit_spin_unlock(PG_locked, &page->flags);\n",
     "\tbit_spin_unlock(SL_locked, &slab->flags.f);\t/* op13: as 6.18's slub.c */\n"),
    # 充电 v2：<../voocphy/...> 与 <../charger_ic/...> 本意是指向 v2 自身目录（Bazel 沙箱经由 v2/include
    # 解析，看不到 package 上层）；此处 package 目录优先且其父目录含 v1 充电代码，v1 的 voocphy 头文件会与
    # v2 枚举冲突（oplus_chg_v2："redefinition of enumerator 'TRACK_CP_ERR_DEFAULT'"）。改为相对当前文件包含。
    ("oplus_hal_adsp.c", "#include <../voocphy/oplus_adsp_voocphy.h>", '#include "../voocphy/oplus_adsp_voocphy.h"'),
    ("oplus_hal_sm8450.c", "#include <../voocphy/oplus_adsp_voocphy.h>", '#include "../voocphy/oplus_adsp_voocphy.h"'),
    # 充电 v2：ADSP 按 6.6 的 enum power_supply_usb_type 编号上报充电器类型，而 6.18 在 APPLE_BRICK_ID
    # 之前插入了 PD_SPR_AVS（9）和 PD_PPS_SPR_AVS（10），使 APPLE_BRICK_ID 从 9 变为 11。使用非原装线接
    # 100W SUPERVOOC 充电头时上报值为 9，被误判为 PD_SPR_AVS 而无分支匹配，退化为 500 mA SDP 且无法触发
    # SUPERVOOC。在消息到达处统一重映射编号，供所有下游读者（类型分支、VOOC 启动、USB supply 的 usb_type）使用
    ("v2/charger_ic/oplus_hal_adsp.c",
     "#define MODEL_DEBUG_BOARD\t\"Debug_Board\"\nstatic void handle_message(struct battery_chg_dev *bcdev, void *data,\n",
     "#define MODEL_DEBUG_BOARD\t\"Debug_Board\"\n"
     "/* op13: the ADSP's charger type (6.6's numbering: 9 was APPLE_BRICK_ID) in 6.18's (scripts/oplus_fix.py) */\n"
     "#define OP13_FW_USB_TYPE_APPLE_BRICK_ID\t9\n"
     "static inline u32 op13_fw_usb_type(u32 v)\n"
     "{\n"
     "\treturn v == OP13_FW_USB_TYPE_APPLE_BRICK_ID ? POWER_SUPPLY_USB_TYPE_APPLE_BRICK_ID : v;\n"
     "}\n\n"
     "static void handle_message(struct battery_chg_dev *bcdev, void *data,\n"),
    ("v2/charger_ic/oplus_hal_adsp.c",
     "\tcase BC_USB_STATUS_GET:\n\t\tpst = &bcdev->psy_list[PSY_TYPE_USB];\n"
     "\t\tif (validate_message(bcdev, resp_msg, len) &&\n\t\t    resp_msg->property_id < pst->prop_count) {\n"
     "\t\t\tpst->prop[resp_msg->property_id] = resp_msg->value;\n",
     "\tcase BC_USB_STATUS_GET:\n\t\tpst = &bcdev->psy_list[PSY_TYPE_USB];\n"
     "\t\tif (validate_message(bcdev, resp_msg, len) &&\n\t\t    resp_msg->property_id < pst->prop_count) {\n"
     "\t\t\tpst->prop[resp_msg->property_id] = resp_msg->property_id == USB_ADAP_TYPE ?\n"
     "\t\t\t\top13_fw_usb_type(resp_msg->value) : resp_msg->value;\t/* op13 */\n"),
    ("v2/charger_ic/oplus_hal_adsp.c",
     "\tcase OPLUS_OPCODE_GET_REQ:\n\t\tpst = &bcdev->oplus_psy;\n"
     "\t\tif (validate_message(bcdev, resp_msg, len) &&\n\t\t    resp_msg->property_id < pst->prop_count) {\n"
     "\t\t\tpst->prop[resp_msg->property_id] = resp_msg->value;\n",
     "\tcase OPLUS_OPCODE_GET_REQ:\n\t\tpst = &bcdev->oplus_psy;\n"
     "\t\tif (validate_message(bcdev, resp_msg, len) &&\n\t\t    resp_msg->property_id < pst->prop_count) {\n"
     "\t\t\tpst->prop[resp_msg->property_id] = resp_msg->property_id == OPLUS_USB_TYPE ?\n"
     "\t\t\t\top13_fw_usb_type(resp_msg->value) : resp_msg->value;\t/* op13 */\n"),
    # IPA（GSI）：通道在 GSI_START_CMD_TIMEOUT_MS 内未启动会触发 GSI_ASSERT()（即 BUG()）导致带锁
    # gsi_ctx->mlock panic。所有调用方（ipa_dp.c 等）均会处理 gsi_start_channel() 错误返回值，
    # 改为解锁并返回错误（walunt236 ce4522d，JlANBA/op13_kernel_6.18 6d4a847）
    ("gsi/gsi.c",
     "\t\tgsi_dump_ch_info(chan_hdl);\n\t\tGSI_ASSERT();\n\t}\n\n\tGSIDBG(\"GSI Channel=%lu Start success\\n\", chan_hdl);\n",
     "\t\tgsi_dump_ch_info(chan_hdl);\n"
     "\t\tmutex_unlock(&gsi_ctx->mlock);\t/* op13: an error, not BUG() (scripts/oplus_fix.py) */\n"
     "\t\treturn -GSI_STATUS_ERROR;\n\t}\n\n\tGSIDBG(\"GSI Channel=%lu Start success\\n\", chan_hdl);\n"),
    ("oplus_adsp_voocphy.c", "#include <../charger_ic/oplus_hal_sm8450.h>", '#include "../charger_ic/oplus_hal_sm8450.h"'),
    ("oplus_adsp_voocphy.c", "#include <../charger_ic/oplus_hal_adsp.h>", '#include "../charger_ic/oplus_hal_adsp.h"'),
    ("oplus_chglib.c", "#include <../voocphy/oplus_voocphy.h>", '#include "../oplus_voocphy.h"'),
    # oplus_locking / sched_assist_locking：利用 6.18 ACK 现有加/解锁 hook 模拟其已移除的锁持有时间 hook
    ("oplus_locking.c", "#include <trace/hooks/dtask.h>\n", "#include <trace/hooks/dtask.h>\n#include <trace/hooks/rwsem.h>\n\n/*\n * op13: android16-6.12's android_vh_record_{mutex,rtmutex,rwsem,pcpu_rwsem}_*starttime(lock,\n * jiffies) on 6.18's lock acquired/released hooks (scripts/oplus_fix.py): the handler gets jiffies\n * when the lock is taken and 0 when it is let go, as the 6.12 hooks called it\n */\n#define K618_LOCKTIME(name, type, acq, rel)\t\t\t\t\t\t\\\nstatic void (*k618_##name##_fn)(void *, type *, unsigned long);\t\t\t\\\nstatic void *k618_##name##_data;\t\t\t\t\t\t\t\\\nstatic void k618_##name##_acq(void *u, type *l)\t\t\t\t\t\\\n{\t\t\t\t\t\t\t\t\t\t\t\\\n\tk618_##name##_fn(k618_##name##_data, l, jiffies);\t\t\t\t\\\n}\t\t\t\t\t\t\t\t\t\t\t\\\nstatic void k618_##name##_rel(void *u, type *l)\t\t\t\t\t\\\n{\t\t\t\t\t\t\t\t\t\t\t\\\n\tk618_##name##_fn(k618_##name##_data, l, 0);\t\t\t\t\t\\\n}\t\t\t\t\t\t\t\t\t\t\t\\\nstatic inline int register_trace_android_vh_##name(void (*fn)(void *, type *, unsigned long), void *data) \\\n{\t\t\t\t\t\t\t\t\t\t\t\\\n\tint ret;\t\t\t\t\t\t\t\t\t\\\n\t\t\t\t\t\t\t\t\t\t\t\\\n\tk618_##name##_fn = fn;\t\t\t\t\t\t\t\t\\\n\tk618_##name##_data = data;\t\t\t\t\t\t\t\\\n\tret = register_trace_android_vh_##acq(k618_##name##_acq, NULL);\t\t\\\n\tif (ret)\t\t\t\t\t\t\t\t\t\\\n\t\treturn ret;\t\t\t\t\t\t\t\t\\\n\tret = register_trace_android_vh_##rel(k618_##name##_rel, NULL);\t\t\\\n\tif (ret)\t\t\t\t\t\t\t\t\t\\\n\t\tunregister_trace_android_vh_##acq(k618_##name##_acq, NULL);\t\t\\\n\treturn ret;\t\t\t\t\t\t\t\t\t\\\n}\t\t\t\t\t\t\t\t\t\t\t\\\nstatic inline int unregister_trace_android_vh_##name(void (*fn)(void *, type *, unsigned long), void *data) \\\n{\t\t\t\t\t\t\t\t\t\t\t\\\n\tunregister_trace_android_vh_##rel(k618_##name##_rel, NULL);\t\t\t\\\n\treturn unregister_trace_android_vh_##acq(k618_##name##_acq, NULL);\t\t\\\n}\nK618_LOCKTIME(record_mutex_lock_starttime, struct mutex, mutex_lock_acquired, mutex_lock_released)\nK618_LOCKTIME(record_rtmutex_lock_starttime, struct rt_mutex, rtmutex_lock_acquired, rtmutex_lock_released)\n#ifdef CONFIG_PCPU_RWSEM_LOCKING_PROTECT\nK618_LOCKTIME(record_pcpu_rwsem_starttime, struct percpu_rw_semaphore, pcpu_rwsem_lock_acquired,\n\tpcpu_rwsem_lock_released)\n#endif\n\n/* an rwsem: taken by a reader or the writer, let go by either */\nstatic void (*k618_rwsem_fn)(void *, struct rw_semaphore *, unsigned long);\nstatic void *k618_rwsem_data;\nstatic void k618_rwsem_racq(void *u, struct rw_semaphore *s, struct list_head *w)\n{\n\tk618_rwsem_fn(k618_rwsem_data, s, jiffies);\n}\nstatic void k618_rwsem_wacq(void *u, struct rw_semaphore *s)\n{\n\tk618_rwsem_fn(k618_rwsem_data, s, jiffies);\n}\nstatic void k618_rwsem_rel(void *u, struct rw_semaphore *s)\n{\n\tk618_rwsem_fn(k618_rwsem_data, s, 0);\n}\nstatic inline int unregister_trace_android_vh_record_rwsem_lock_starttime(\n\tvoid (*fn)(void *, struct rw_semaphore *, unsigned long), void *data)\n{\n\tunregister_trace_android_vh_clear_rwsem_writer_owned(k618_rwsem_rel, NULL);\n\tunregister_trace_android_vh_clear_rwsem_reader_owned(k618_rwsem_rel, NULL);\n\tunregister_trace_android_vh_record_rwsem_writer_owned(k618_rwsem_wacq, NULL);\n\treturn unregister_trace_android_vh_record_rwsem_reader_owned(k618_rwsem_racq, NULL);\n}\nstatic inline int register_trace_android_vh_record_rwsem_lock_starttime(\n\tvoid (*fn)(void *, struct rw_semaphore *, unsigned long), void *data)\n{\n\tint ret;\n\n\tk618_rwsem_fn = fn;\n\tk618_rwsem_data = data;\n\tret = register_trace_android_vh_record_rwsem_reader_owned(k618_rwsem_racq, NULL);\n\tif (!ret)\n\t\tret = register_trace_android_vh_record_rwsem_writer_owned(k618_rwsem_wacq, NULL);\n\tif (!ret)\n\t\tret = register_trace_android_vh_clear_rwsem_reader_owned(k618_rwsem_rel, NULL);\n\tif (!ret)\n\t\tret = register_trace_android_vh_clear_rwsem_writer_owned(k618_rwsem_rel, NULL);\n\tif (ret)\n\t\tunregister_trace_android_vh_record_rwsem_lock_starttime(fn, data);\n\treturn ret;\n}\n"),
    ("sched_assist_locking.c", "#include <trace/hooks/dtask.h>\n", "#include <trace/hooks/dtask.h>\n#include <trace/hooks/rwsem.h>\n\n/*\n * op13: android16-6.12's android_vh_record_{mutex,rtmutex,rwsem,pcpu_rwsem}_*starttime(lock,\n * jiffies) on 6.18's lock acquired/released hooks (scripts/oplus_fix.py): the handler gets jiffies\n * when the lock is taken and 0 when it is let go, as the 6.12 hooks called it\n */\n#define K618_LOCKTIME(name, type, acq, rel)\t\t\t\t\t\t\\\nstatic void (*k618_##name##_fn)(void *, type *, unsigned long);\t\t\t\\\nstatic void *k618_##name##_data;\t\t\t\t\t\t\t\\\nstatic void k618_##name##_acq(void *u, type *l)\t\t\t\t\t\\\n{\t\t\t\t\t\t\t\t\t\t\t\\\n\tk618_##name##_fn(k618_##name##_data, l, jiffies);\t\t\t\t\\\n}\t\t\t\t\t\t\t\t\t\t\t\\\nstatic void k618_##name##_rel(void *u, type *l)\t\t\t\t\t\\\n{\t\t\t\t\t\t\t\t\t\t\t\\\n\tk618_##name##_fn(k618_##name##_data, l, 0);\t\t\t\t\t\\\n}\t\t\t\t\t\t\t\t\t\t\t\\\nstatic inline int register_trace_android_vh_##name(void (*fn)(void *, type *, unsigned long), void *data) \\\n{\t\t\t\t\t\t\t\t\t\t\t\\\n\tint ret;\t\t\t\t\t\t\t\t\t\\\n\t\t\t\t\t\t\t\t\t\t\t\\\n\tk618_##name##_fn = fn;\t\t\t\t\t\t\t\t\\\n\tk618_##name##_data = data;\t\t\t\t\t\t\t\\\n\tret = register_trace_android_vh_##acq(k618_##name##_acq, NULL);\t\t\\\n\tif (ret)\t\t\t\t\t\t\t\t\t\\\n\t\treturn ret;\t\t\t\t\t\t\t\t\\\n\tret = register_trace_android_vh_##rel(k618_##name##_rel, NULL);\t\t\\\n\tif (ret)\t\t\t\t\t\t\t\t\t\\\n\t\tunregister_trace_android_vh_##acq(k618_##name##_acq, NULL);\t\t\\\n\treturn ret;\t\t\t\t\t\t\t\t\t\\\n}\t\t\t\t\t\t\t\t\t\t\t\\\nstatic inline int unregister_trace_android_vh_##name(void (*fn)(void *, type *, unsigned long), void *data) \\\n{\t\t\t\t\t\t\t\t\t\t\t\\\n\tunregister_trace_android_vh_##rel(k618_##name##_rel, NULL);\t\t\t\\\n\treturn unregister_trace_android_vh_##acq(k618_##name##_acq, NULL);\t\t\\\n}\nK618_LOCKTIME(record_mutex_lock_starttime, struct mutex, mutex_lock_acquired, mutex_lock_released)\nK618_LOCKTIME(record_rtmutex_lock_starttime, struct rt_mutex, rtmutex_lock_acquired, rtmutex_lock_released)\n#ifdef CONFIG_PCPU_RWSEM_LOCKING_PROTECT\nK618_LOCKTIME(record_pcpu_rwsem_starttime, struct percpu_rw_semaphore, pcpu_rwsem_lock_acquired,\n\tpcpu_rwsem_lock_released)\n#endif\n\n/* an rwsem: taken by a reader or the writer, let go by either */\nstatic void (*k618_rwsem_fn)(void *, struct rw_semaphore *, unsigned long);\nstatic void *k618_rwsem_data;\nstatic void k618_rwsem_racq(void *u, struct rw_semaphore *s, struct list_head *w)\n{\n\tk618_rwsem_fn(k618_rwsem_data, s, jiffies);\n}\nstatic void k618_rwsem_wacq(void *u, struct rw_semaphore *s)\n{\n\tk618_rwsem_fn(k618_rwsem_data, s, jiffies);\n}\nstatic void k618_rwsem_rel(void *u, struct rw_semaphore *s)\n{\n\tk618_rwsem_fn(k618_rwsem_data, s, 0);\n}\nstatic inline int unregister_trace_android_vh_record_rwsem_lock_starttime(\n\tvoid (*fn)(void *, struct rw_semaphore *, unsigned long), void *data)\n{\n\tunregister_trace_android_vh_clear_rwsem_writer_owned(k618_rwsem_rel, NULL);\n\tunregister_trace_android_vh_clear_rwsem_reader_owned(k618_rwsem_rel, NULL);\n\tunregister_trace_android_vh_record_rwsem_writer_owned(k618_rwsem_wacq, NULL);\n\treturn unregister_trace_android_vh_record_rwsem_reader_owned(k618_rwsem_racq, NULL);\n}\nstatic inline int register_trace_android_vh_record_rwsem_lock_starttime(\n\tvoid (*fn)(void *, struct rw_semaphore *, unsigned long), void *data)\n{\n\tint ret;\n\n\tk618_rwsem_fn = fn;\n\tk618_rwsem_data = data;\n\tret = register_trace_android_vh_record_rwsem_reader_owned(k618_rwsem_racq, NULL);\n\tif (!ret)\n\t\tret = register_trace_android_vh_record_rwsem_writer_owned(k618_rwsem_wacq, NULL);\n\tif (!ret)\n\t\tret = register_trace_android_vh_clear_rwsem_reader_owned(k618_rwsem_rel, NULL);\n\tif (!ret)\n\t\tret = register_trace_android_vh_clear_rwsem_writer_owned(k618_rwsem_rel, NULL);\n\tif (ret)\n\t\tunregister_trace_android_vh_record_rwsem_lock_starttime(fn, data);\n\treturn ret;\n}\n"),
    # sched_assist 复制的 fair.c 代码：6.18 的 sched.h 已提供 static inline 的 attach_task()/attach_one_task()
    # 并声明了 sysctl_sched_migration_cost（const_debug 已移除）：避让重名并将迁移开销改为模块私有变量
    ("sa_balance.c",
     "const_debug unsigned int sysctl_sched_migration_cost\t= 500000UL;\n",
     "/* op13: its own copy; sched.h declares the kernel's (scripts/oplus_fix.py) */\n"
     "static unsigned int k618_sched_migration_cost = 500000UL;\n"
     "#define sysctl_sched_migration_cost k618_sched_migration_cost\n"),
    ("sa_balance.c",
     "static void attach_task(struct rq *rq, struct task_struct *p)\n{\n",
     "static void __maybe_unused k618_fair_attach_task(struct rq *rq, struct task_struct *p)\n{\n"),
    ("sa_balance.c",
     "static void attach_one_task(struct rq *rq, struct task_struct *p)\n{\n",
     "static void __maybe_unused k618_fair_attach_one_task(struct rq *rq, struct task_struct *p)\n{\n"),
    # Wi-Fi（qcacld sme_api.c，一加扩展低延迟等级）：本次构建中 struct cfg_values 缺少这两个 ini 字段
    # （"no member named '__CFG_LATENCY_FLAGS_LOW_EXT_internal'"）：直接改用其默认值（cfg_mlme_fe_wlm.h
    # 的 CFG_DEFAULT_*_EXT_FLAGS）替代 ini 查询
    ("sme_api.c", "cfg_get(mac->psoc, CFG_LATENCY_FLAGS_LOW_EXT)", "\"0x184c03\" /* op13 */"),
    ("sme_api.c", "cfg_get(mac->psoc, CFG_LATENCY_FLAGS_ULTLOW_EXT)", "\"0x180c03\" /* op13 */"),
    # 无线手写笔（经由 Makefile 构建）依赖 oplus_project.h 的启动模式宏（FACTORY_MODE），
    # 这些宏受一加高通平台开关控制（原厂内核配置中默认开启）
    ("oplus_cps8601.c",
     "#ifndef CONFIG_DISABLE_OPLUS_FUNCTION\n#include <soc/oplus/system/oplus_project.h>",
     "#ifndef CONFIG_OPLUS_SYSTEM_KERNEL_QCOM\t/* op13: scripts/oplus_fix.py */\n#define CONFIG_OPLUS_SYSTEM_KERNEL_QCOM 1\n#endif\n"
     "#ifndef CONFIG_DISABLE_OPLUS_FUNCTION\n#include <soc/oplus/system/oplus_project.h>"),
    # cnss2 遍历芯片 "iommu-addresses" 时假定 of_translate_dma_region() 总能前移：遇无法翻译的表项时
    # 它返回 NULL，循环继续从 NULL 死转（test-55：第一阶段卡死在 CPU 6）。遇 NULL 立即终止遍历，与内核
    # of_iommu 一致（tools/prep_common.sh 同时恢复了这些表项的正常翻译）
    ("cnss2/pci_qcom.c",
     "\t\tmaps = of_translate_dma_region(pci_dev->dev.of_node, maps,\n\t\t\t\t\t       &iova, &length);\n",
     "\t\tmaps = of_translate_dma_region(pci_dev->dev.of_node, maps,\n\t\t\t\t\t       &iova, &length);\n"
     "\t\tif (!maps) {\t/* op13: does not translate (scripts/oplus_fix.py) */\n"
     "\t\t\tof_node_put(of_node);\n\t\t\treturn -EINVAL;\n\t\t}\n"),
    # OnePlus 13 的 EVA（相机视觉引擎）、视频和相机驱动必须使用其自身版本以匹配 CamX 和媒体栈接口。
    # 两处 6.18 变更曾导致 EVA 与视频编译失败（回退到 OnePlus 15 驱动后 test-57 相机黑屏、provider 卡在 CamX open）。
    # EVA 在客户端文件表中查找 dma-buf fd：files_lookup_fd_rcu() 与旧 get_file_rcu() 已移除，
    # 改用 6.18 辅助接口（参照 fs/file.c 的 __fget_files_rcu：先加引用再校验槽位仍指向该文件）
    ("eva/msm_cvp_buf.c",
     "loop:\n#if (LINUX_VERSION_CODE < KERNEL_VERSION(5, 13, 0))\n\tfile = fcheck_files(files, fd);\n#else\n"
     "\tfile = files_lookup_fd_rcu(files, fd);\n#endif\n\tif (file) {\n"
     "\t\t/* File object ref couldn't be taken.\n"
     "\t\t * dup2() atomicity guarantee is the reason\n"
     "\t\t * we loop to catch the new file (or NULL pointer)\n\t\t */\n"
     "\t\tif (file->f_mode & mask)\n\t\t\tfile = NULL;\n"
     "\t\telse if (!get_file_rcu(file))\n\t\t\tgoto loop;\n\t}\n",
     "loop:\n"
     "\t/* op13: 6.18's lookup, as fs/file.c's __fget_files_rcu (scripts/oplus_fix.py) */\n"
     "\tfile = files_lookup_fd_raw(files, fd);\n"
     "\tif (file && (file->f_mode & mask)) {\n\t\tfile = NULL;\n"
     "\t} else if (file) {\n"
     "\t\tif (!file_ref_get(&file->f_ref))\n\t\t\tgoto loop;\n"
     "\t\tif (unlikely(files_lookup_fd_raw(files, fd) != file)) {\n"
     "\t\t\tfput(file);\n\t\t\tgoto loop;\n\t\t}\n\t}\n"),
    # 视频：6.13 移除 devm_pm_opp_attach_genpd()，改用 devm_pm_domain_attach_list() 绑定并链接电源域，
    # 与 OnePlus 15 驱动一致
    ("vidc/src/resources.c",
     "\t/* populate opp power domains(for rails) */\n"
     "\trc = devm_pm_opp_attach_genpd(&core->pdev->dev, opp_tbl, &opp_vdevs);\n"
     "\trc = -EINVAL;\n\tif (rc)\n\t\treturn rc;\n\n"
     "\t/* create device_links b/w consumer(dev) and multiple suppliers(mx, mmcx) */\n"
     "\tfor (cnt = 0; cnt < opp_count; cnt++) {\n"
     "\t\trc = devm_opp_dl_get(&core->pdev->dev, opp_vdevs[cnt]);\n"
     "\t\tif (rc) {\n"
     "\t\t\td_vpr_e(\"%s: failed to create dl: %s\\n\",\n"
     "\t\t\t\t__func__, dev_name(opp_vdevs[cnt]));\n"
     "\t\t\treturn rc;\n\t\t}\n\t}\n",
     "#if (KERNEL_VERSION(6, 13, 0) <= LINUX_VERSION_CODE)\t/* op13 (scripts/oplus_fix.py) */\n"
     "\t{\n"
     "\t\tstruct dev_pm_domain_attach_data k618_pd = {\n"
     "\t\t\t.pd_names = opp_tbl,\n\t\t\t.num_pd_names = opp_count,\n"
     "\t\t\t.pd_flags = PD_FLAG_DEV_LINK_ON,\n\t\t};\n"
     "\t\tstruct dev_pm_domain_list *k618_pds;\n\n"
     "\t\trc = devm_pm_domain_attach_list(&core->pdev->dev, &k618_pd, &k618_pds);\n"
     "\t\tif (rc < 0)\n\t\t\treturn rc;\n\t\trc = 0;\n\t}\n"
     "#else\n"
     "\t/* populate opp power domains(for rails) */\n"
     "\trc = devm_pm_opp_attach_genpd(&core->pdev->dev, opp_tbl, &opp_vdevs);\n"
     "\trc = -EINVAL;\n\tif (rc)\n\t\treturn rc;\n\n"
     "\t/* create device_links b/w consumer(dev) and multiple suppliers(mx, mmcx) */\n"
     "\tfor (cnt = 0; cnt < opp_count; cnt++) {\n"
     "\t\trc = devm_opp_dl_get(&core->pdev->dev, opp_vdevs[cnt]);\n"
     "\t\tif (rc) {\n"
     "\t\t\td_vpr_e(\"%s: failed to create dl: %s\\n\",\n"
     "\t\t\t\t__func__, dev_name(opp_vdevs[cnt]));\n"
     "\t\t\treturn rc;\n\t\t}\n\t}\n#endif\n"),
    # 视频：6.18 的 vb2_queue_init() 拒绝既无 lock 又无 wait_prepare/wait_finish 的队列（6.6 无此校验）。
    # 两个元数据队列均未设置，导致打开 /dev/video32/33 全部失败（"vb2q_init: vb2_queue_init failed for
    # type 14"，向客户端返回 -ENOMEM），媒体栈被迫回退软解（播放卡顿、录像中断、录屏失败）。
    # 参照两个 m2m 队列及 OnePlus 15 驱动，为其复用实例队列锁
    ("vidc/src/msm_vidc_driver.c",
     "\tq->type = type;\n\tq->io_modes = VB2_MMAP | VB2_DMABUF;\n",
     "\tif (!q->lock)\t/* op13: 6.18 needs a lock (scripts/oplus_fix.py) */\n"
     "\t\tq->lock = &inst->ctx_q_lock;\n"
     "\tq->type = type;\n\tq->io_modes = VB2_MMAP | VB2_DMABUF;\n"),
    # uxmem_opt 通过 android_vh_alloc_pages_reclaim_bypass 为 UI 关键任务从内存池发页；6.18 中该 hook
    # 位于 __alloc_frozen_pages 内，返回的页必须处于冻结状态（refcount 为 0），由外层 alloc_pages() 自行设置
    # 引用计数，slab 则保持页冻结。page_pool_fill() 从 alloc_pages() 拿到的池页仍带着引用计数 1（6.6 的
    # post_alloc_hook 允许如此），导致 slab 释放时每次都报 "BUG: Bad page state ... nonzero _refcount"——
    # 启用该池的 ColorOS 17 单次开机触发数百次（scripts/oplus_fix.py）
    ("uxmem_opt.c",
     "\t\t\t} else {\n\t\t\t\tif (gfp_mask & __GFP_SKIP_KASAN) {\n",
     "\t\t\t} else {\n"
     "\t\t\t\t/* op13: 6.18 wants it frozen here (scripts/oplus_fix.py) */\n"
     "\t\t\t\tset_page_count(page, 0);\n"
     "\t\t\t\tif (gfp_mask & __GFP_SKIP_KASAN) {\n"),
    # uxmem_opt 的 kvmalloc hook：6.12 起 android_vh_kvmalloc_node_use_vmalloc 收到的是 kvmalloc 自身标志
    # 而非 6.6 仅用于 kmalloc 的副本，因此为 UX 任务清除 __GFP_DIRECT_RECLAIM 会一并禁用 vmalloc 回退：
    # 缺乏连续块时 UX 任务申请 >8 KB 即告失败。ColorOS 17 将应用渲染线程标记为 UX，导致 KGSL 页数组
    # （18.5 MB 缓冲区对应 37 KB kvcalloc）静默失败，引发 Vulkan OOM、花屏、黑屏截图。
    # 对齐 OnePlus 15（6.12）做法不改标志（6.18 的 kmalloc_gfp_adjust 本就会先尝试不触发直接回收的 kmalloc）
    ("uxmem_opt.c",
     "\tif (test_task_ux(current) && (size > UXMEM_POOL_MAX_PAGES * PAGE_SIZE)) {\n"
     "\t\t*kmalloc_flags &= ~__GFP_DIRECT_RECLAIM;\n\t\t*use_vmalloc = false;\n",
     "\tif (test_task_ux(current) && (size > UXMEM_POOL_MAX_PAGES * PAGE_SIZE)) {\n"
     "\t\t/* op13: flags as they are, as the OnePlus 15's (scripts/oplus_fix.py) */\n"
     "\t\t*use_vmalloc = false;\n"),
    # GEAS 按 bwmon 建立的 sysctl 目录（/proc/sys/geas/<bwmon>/：frame_drive、sec_voting_enhanced、
    # cur_ib、cur_ab）：6.18 的 register_sysctl() 展开为 register_sysctl_sz(..., ARRAY_SIZE(table))，
    # 而 struct hwmon_node_ext 的数组长达 30 项却仅填了 4 项，多余空项触发检查失败
    # （"sysctl table check failed: ... procname is null"，test-70）导致全部未注册。改按实际 4 项注册
    ("geas_sysctrl.c",
     "\tregister_sysctl(sysctrl_dir, bwmon_ext->geas_table);\n",
     "\t/* op13: 6.18 counts the array, not to a sentinel (scripts/oplus_fix.py) */\n"
     "\tregister_sysctl_sz(sysctrl_dir, bwmon_ext->geas_table, ARRAY_SIZE(geas_table));\n"),
    # （其自测表末尾的空哨兵项同样会触发检查失败：6.18 已废除哨兵项）
    ("geas_sysctrl.c",
     "\t},\n\t{},\n};\n\nvoid geas_init_proc(void)",
     "\t},\n};\n\nvoid geas_init_proc(void)"),
    # schedinfo 的热线程 slab 缓存：构造函数只做清零，而每次分配又用 kmem_cache_zalloc()——
    # 带构造函数的缓存叠加 __GFP_ZERO 会在 new_slab() 触发 WARN（slub.c:3381，tick 上下文，test-70）。
    # zalloc 本身已保证清零，去掉构造函数即可
    ("osi_hotthread.c",
     "\t\t\tSLAB_PANIC|SLAB_ACCOUNT, init_hot_thread_struct);\n",
     "\t\t\tSLAB_PANIC|SLAB_ACCOUNT, NULL);\t/* op13: zalloc'd (scripts/oplus_fix.py) */\n"),
    ("osi_hotthread.c",
     "static void init_hot_thread_struct(void *ptr)\n",
     "static void __maybe_unused init_hot_thread_struct(void *ptr)\n"),
    # sysfs 拒绝全局可写属性：运行时会触发 WARN 并自动降权为 0664（test-70）。直接设为 0664 消除告警
    ("oplus_sync_fence.c",
     "\t\t\t.mode = S_IRUGO | S_IWUGO, /*0666*/\n",
     "\t\t\t.mode = S_IRUGO | S_IWUSR | S_IWGRP, /* op13: 0664, as sysfs makes it (scripts/oplus_fix.py) */\n"),
    # 高通 Wi-Fi 平台驱动在 probe 时给芯片上电，但直到固件 QMI 服务就绪才申请 SOL 中断：上电时
    # enable_irq_wake() 因尚无 IRQ 而跳过，首次下电（校准后）却关闭了从未开启的唤醒——触发
    # "Unbalanced IRQ 418 wake disable" WARN（test-70）。改为申请中断时若芯片已上电即补开唤醒
    ("cnss2/main.c",
     "\t\tcnss_pr_err(\"Failed to request device SOL IRQ, err = %d\\n\", ret);\n\t\tgoto free_gpio;\n\t}\n\n\treturn 0;\n",
     "\t\tcnss_pr_err(\"Failed to request device SOL IRQ, err = %d\\n\", ret);\n\t\tgoto free_gpio;\n\t}\n\n"
     "\t/* op13: on already: armed as cnss_power_on_device() would have (scripts/oplus_fix.py) */\n"
     "\tif (plat_priv->powered_on)\n\t\tcnss_enable_dev_sol_irq(plat_priv);\n\n\treturn 0;\n"),
    # mm_osvelte 借用空闲的 PF_ 位存放每任务标志。6.18 LTS 将 0x00800000 分配给 PF_NO_NOTIFY_SIGNAL
    # （no_notify_signal_save()），导致 PF__HOLE__00800000 消失（test-72 首次构建导致 mm_osvelte 及依赖它的
    # 4 个模块编译失败），且复用该位会干扰内核自身标志。现将 boost 标志迁至仅剩的空闲位 0x40000000
    # （0x01000000 与 0x02000000 为其另两位，其中 PF_SHRINK_ANON 与 HybridSwap 共用）
    ("mm_osvelte/common.h",
     "#define PF_MEMALLOC_BOOST\tPF__HOLE__00800000\n",
     "#define PF_MEMALLOC_BOOST\tPF__HOLE__40000000\t/* op13: 0x00800000 is the kernel's in 6.18 LTS (scripts/oplus_fix.py) */\n"),
    # osml_monitor 轮询线程在监控关闭时以不可中断睡眠空等，每 2 分钟触发 hung task 告警并计入平均负载
    # （test-70）。改为可中断睡眠（与一加新版 oplus_slc/osml.c 一致）；内核线程不收信号，不会被意外唤醒
    ("osml_monitor/osml_monitor.c",
     "\t\tif (!osml_enable) {\n\t\t\tset_current_state(TASK_UNINTERRUPTIBLE);\n",
     "\t\tif (!osml_enable) {\n\t\t\tset_current_state(TASK_INTERRUPTIBLE);\t/* op13 (scripts/oplus_fix.py) */\n"),
    # 充电 v2 的 chg_err：每调用点限流为每 10 秒最多 3 条。其初始化 work 在第二阶段 ADSP 电量计/降压芯片
    # 就绪前每 100 ms 重试并打印 2 条错误，约 40 秒就会覆盖 pstore 全部 160 KB 环形缓冲（test-55 丢失卡死日志）
    ("v2/include/oplus_chg.h",
     '#define chg_err(fmt, ...)                                                      \\\n'
     '\t({                                                                     \\\n'
     '\t\tif (oplus_log_level >= LOG_LEVEL_ERR)                          \\\n'
     '\t\t\tprintk(KERN_ERR "[ERROR]: OPLUS_CHG" pr_fmt(fmt),      \\\n',
     '/* op13: rate-limited per call site (scripts/oplus_fix.py) */\n'
     '#define chg_err(fmt, ...)                                                      \\\n'
     '\t({                                                                     \\\n'
     '\t\tstatic DEFINE_RATELIMIT_STATE(k618_chg_rs, 10 * HZ, 3);       \\\n'
     '\t\tif (oplus_log_level >= LOG_LEVEL_ERR && __ratelimit(&k618_chg_rs)) \\\n'
     '\t\t\tprintk(KERN_ERR "[ERROR]: OPLUS_CHG" pr_fmt(fmt),      \\\n'),
    # locking_strategy 将每锁计数存在 struct mutex 的 OEM 数据中：6.6/6.12 为 u64[2] 数组，因此
    # lock->android_oem_data1 退化为地址；6.18 改为单个 u64，原强转把值 0 当作指针解引用导致任意
    # 竞争互斥锁 oops（test-54 boot-full 死锁）
    ("synchronize/mutex.h",
     "return (struct oplus_mutex *)lock->android_oem_data1;",
     "return (struct oplus_mutex *)&lock->android_oem_data1;\t/* op13: a u64 in 6.18 (scripts/oplus_fix.py) */"),
    # locking_strategy 的 rwsem.c 自带 rwsem_owner()/is_rwsem_reader_owned()，而 6.18 linux/rwsem.h
    # 现已将其声明为非 static：改名避让
    ("rwsem.c",
     "static inline struct task_struct *rwsem_owner(struct rw_semaphore *sem)\n",
     "/* op13: 6.18's rwsem.h declares these (scripts/oplus_fix.py) */\n"
     "#define rwsem_owner k618_rwsem_owner\n#define is_rwsem_reader_owned k618_is_rwsem_reader_owned\n"
     "static inline struct task_struct *rwsem_owner(struct rw_semaphore *sem)\n"),
    # 为 OnePlus 13 自带 cnss2（匹配本机 DT）补齐 OnePlus 15 Wi-Fi 驱动调用的两个 6.12 平台接口：
    # 本版 cnss2 自行选择固件无需 chip name，且 OnePlus 13 DT 无 TSF GPIO。（update_status 的 kCFI
    # 原型修正见 scripts/vendor_fix.py）
    ("cnss2/main.c",
     "EXPORT_SYMBOL(cnss_remove_pm_qos);\n",
     "EXPORT_SYMBOL(cnss_remove_pm_qos);\n\n"
     "/* op13: what the OnePlus 15's qcacld calls (scripts/oplus_fix.py) */\n"
     "struct cnss_wlan_host_param;\n"
     "int cnss_set_host_param(struct device *dev, struct cnss_wlan_host_param *param)\n"
     "{\n\treturn 0;\n}\nEXPORT_SYMBOL(cnss_set_host_param);\n\n"
     "int cnss_get_wlan_tsf_gpio(struct device *dev)\n{\n\treturn -EINVAL;\n}\n"
     "EXPORT_SYMBOL(cnss_get_wlan_tsf_gpio);\n",
     "cnss_set_host_param"),
    # ……以及 kiwi 的 qcacld 按设备查询 PCIe IOVA 范围（同 OnePlus 15 cnss2，封装本版已有的 cnss_pci_get_iova()）
    ("cnss2/pci.c",
     "int cnss_pci_get_iova_ipa(struct cnss_pci_data *pci_priv, u64 *addr, u64 *size)\n",
     "/* op13: as the OnePlus 15's cnss2 (scripts/oplus_fix.py) */\n"
     "int cnss_pci_get_iova_info(struct device *dev, u64 *addr, u64 *size)\n{\n"
     "\treturn cnss_pci_get_iova(cnss_get_pci_priv(to_pci_dev(dev)), addr, size);\n}\n"
     "EXPORT_SYMBOL(cnss_pci_get_iova_info);\n\n"
     "int cnss_pci_get_iova_ipa(struct cnss_pci_data *pci_priv, u64 *addr, u64 *size)\n",
     "cnss_pci_get_iova_info"),
    # 一加发布的 OnePlus 13 充电源码（oplus_chg_v2）本身无法编译：hl7603_hardware_init() 中 "ic_dev is NULL"
    # 判断缺少右花括号，导致其后所有函数报错（此前只能退而使用已补右花括号的 OnePlus 15 充电驱动）
    ("charger_ic/oplus_hal_hl7603.c",
     "\t\tchg_err(\"chip->ic_dev is NULL\\n\");\n\t\treturn 0;\n\t\n\trc = hl7603_read(chip, DEV_ID_REV_REG,",
     "\t\tchg_err(\"chip->ic_dev is NULL\\n\");\n\t\treturn 0;\n\t}\t/* op13: the brace OnePlus' source lacks (scripts/oplus_fix.py) */\n\n\trc = hl7603_read(chip, DEV_ID_REV_REG,"),
    # OnePlus 13 的 btfm_slim_codec（含 OnePlus 15 缺失的蓝牙超时/初始化错误计数）的 slimbus ID 表缺少
    # 末尾空项：6.18 modpost 直接拒编（"btfm_slim_id[] is not terminated with a NULL entry"）且匹配会越界
    ("bt-kernel/slimbus/btfm_slim.c",
     "\t.prod_code = 0x220,\n\t.dev_index = 0x1,\n\t.instance = 0x0,\n\t}\n};\n",
     "\t.prod_code = 0x220,\n\t.dev_index = 0x1,\n\t.instance = 0x0,\n\t},\n"
     "\t{ }\t/* op13: the table's end (scripts/oplus_fix.py) */\n};\n"),
    # kp_freeze_detect 的 trace 事件在一处 __assign_str() 后漏了分号（6.6 的宏自带代码块）
    ("kp_freeze_detect/kp_freeze_trace.h",
     "\t\t__assign_str(event_id)\n\t\t__assign_str(comm);\n",
     "\t\t__assign_str(event_id);\t/* op13: the missing ';' (scripts/oplus_fix.py) */\n\t\t__assign_str(comm);\n"),
    # WALT governor（sched-walt，scripts/build_walt.sh）在接管各 policy 时调用 cb_stuff_init() 初始化
    # cpufreq_bouncing（OnePlus 15 副本导出了该符号；OnePlus 13 副本有相同函数且自带防重入保护，仅缺导出）
    ("cpufreq_bouncing/cpufreq_bouncing.c",
     "\t\tinit_complete = true;\n\t}\n}\n\n\nstatic int cpufreq_bouncing_register_callback(",
     "\t\tinit_complete = true;\n\t}\n}\nEXPORT_SYMBOL_GPL(cb_stuff_init);\t/* op13: for WALT (scripts/oplus_fix.py) */\n\n\n"
     "static int cpufreq_bouncing_register_callback(",
     "EXPORT_SYMBOL_GPL(cb_stuff_init);"),
    # --- OnePlus 13 调度组（sched_assist 及其下游模块），参照一加 6.12 移植（OnePlus 15 源码树）适配 ---
    # 一加 6.6 内核在 account_process_tick() 自设 hook（android_vh_account_process_tick_gran），由
    # sched_assist 转发为自定义的带 ticks 参数的 android_vh_account_task_time。6.18（同 6.12）内核自带
    # android_vh_account_task_time 并直接触发（每次 1 tick，无 ticks 参数）：sched_assist 不再定义或转发，
    # 下游改为直接挂载内核 hook（经由 cputime.h 引入）
    ("sched/sched_assist/cputime.h",
     "DECLARE_HOOK(android_vh_account_task_time,\n"
     "\tTP_PROTO(struct task_struct *p, struct rq *rq, int user_tick, int ticks),\n"
     "\tTP_ARGS(p, rq, user_tick, ticks));\n",
     "/* op13: the kernel's own since 6.12: 3 arguments, one tick a call (scripts/oplus_fix.py) */\n"
     "#include <trace/hooks/sched.h>\n"),
    ("sched/sched_assist/sa_common.c",
     '#define CREATE_TRACE_POINTS\n#include "cputime.h"\n#undef CREATE_TRACE_POINTS\n',
     '#include "cputime.h"\t/* op13: the kernel\'s hook, not created here (scripts/oplus_fix.py) */\n'),
    ("sched/sched_assist/sa_common.c",
     "\tif (*ticks == 0)\n\t\treturn;\n\ttrace_android_vh_account_task_time(p, rq, user_tick, *ticks);\n}\n"
     "EXPORT_TRACEPOINT_SYMBOL_GPL(android_vh_account_task_time);\n",
     "\t/* op13: the kernel fires android_vh_account_task_time itself (scripts/oplus_fix.py) */\n}\n"),
    ("sched/sched_assist/sched_assist.c",
     "\tREGISTER_TRACE_VH(android_vh_account_process_tick_gran, android_vh_account_process_tick_gran_handler);\n",
     "\t/* op13: no android_vh_account_process_tick_gran in 6.18 (scripts/oplus_fix.py) */\n"),
    # （sched_info 使用 android_vh_irqtime_account_process_tick：CONFIG_IRQ_TIME_ACCOUNTING=y，仍为 4 参）
    ("sched/task_cpustats/task_cpustats.c",
     "static void account_task_time_handler(void *data, struct task_struct *p, struct rq *rq, int user_tick, int ticks)\n{\n",
     "static void account_task_time_handler(void *data, struct task_struct *p, struct rq *rq, int user_tick)\n{\n"
     "\tconst int ticks = 1;\t/* op13: the kernel's hook, a tick a call (scripts/oplus_fix.py) */\n"),
    ("sched/task_sched/task_sched_info.c",
     "static void ctp_send_message_handler(void *data, struct task_struct *p, struct rq *rq, int user_tick, int ticks)\n",
     "static void ctp_send_message_handler(void *data, struct task_struct *p, struct rq *rq, int user_tick)\t/* op13 */\n"),
    ("detection/task_overtime.c",
     "void get_task_time_handler(void *data, struct task_struct *task, struct rq *rq, int tick, int ticks)\n{\n",
     "void get_task_time_handler(void *data, struct task_struct *task, struct rq *rq, int tick)\t/* op13: 6.18's hook */\n{\n"
     "\tconst int ticks = 1;\t/* op13: a tick a call (scripts/oplus_fix.py) */\n"),
    # （5.16 起 arm64 上 task_struct 的 cpu 存放在 thread_info 中，需用 task_cpu()）
    ("detection/task_overtime.c", "cpufreq_quick_get(task->cpu)", "cpufreq_quick_get(task_cpu(task))"),
    # 6.8 起 sched_stat_runtime tracepoint 移除 vruntime 参数
    ("sched/sched_assist/sa_priority.c",
     "void android_vh_sched_stat_runtime_handler(void *unused, struct task_struct *task, u64 delta_exec, u64 vruntime)\n",
     "void android_vh_sched_stat_runtime_handler(void *unused, struct task_struct *task, u64 delta_exec)\t/* op13: 6.8+ */\n"),
    ("sched/sched_assist/sa_priority.h",
     "void android_vh_sched_stat_runtime_handler(void *unused, struct task_struct *task, u64 delta_exec, u64 vruntime);\n",
     "void android_vh_sched_stat_runtime_handler(void *unused, struct task_struct *task, u64 delta_exec);\t/* op13: 6.8+ */\n"),
    # 6.18 的 android_vh_reweight_entity 在 reweight_entity() 内部调用并传入目标权重；一加旧回调按 6.6 语义
    # 自行重设权重。一加 6.12 移植暂不注册该回调（"until the gki image contains the android_vh_reweight_entity
    # newest hook"）：此处保持一致
    ("sched/sched_assist/sched_assist.c",
     "#ifdef CONFIG_OPLUS_SCHED_GROUP_OPT\n\tREGISTER_TRACE_VH(android_vh_reweight_entity, android_vh_reweight_entity_handler);\n#endif\n",
     "#if 0\t/* op13: 6.18's hook sets the weight inside reweight_entity(), as OnePlus' 6.12 port (scripts/oplus_fix.py) */\n"
     "\tREGISTER_TRACE_VH(android_vh_reweight_entity, android_vh_reweight_entity_handler);\n#endif\n"),
    # 6.12 起内核自带 task_is_runnable()（在运行队列且未延迟出队）：将一加同名函数（在运行队列、TASK_RUNNING、
    # 未在 CPU 上运行）按其 6.12 移植重命名为 oplus_task_is_runnable
    ("sched/sched_assist/sa_common.c",
     "bool task_is_runnable(struct task_struct *task)\n{\n",
     "bool oplus_task_is_runnable(struct task_struct *task)\t/* op13: the kernel has task_is_runnable() */\n{\n"),
    ("sched/sched_assist/sa_common.h",
     "bool task_is_runnable(struct task_struct *task);\n",
     "bool oplus_task_is_runnable(struct task_struct *task);\t/* op13 */\n"),
    # sched_ext（HMBird II）：其任务优先级也在 fair 区间内，sched_assist 与 locking_strategy 绝不可将其误当
    # fair 类任务（否则 UX/锁保护队列将其交给 pick_next_task_fair() 触发 __rb_erase_color 空指针解引用）。
    # 源自 Shaosu 的 HMBird II 移植（JlANBA/op13_hmbird_II_6.18）。仅在 OP13_HMBIRD=1 时经由下方 HMBIRD_EDITS 应用。
    ("sched/sched_assist/sa_balance.c",
     "if (!task_is_runnable(task))",
     "if (!oplus_task_is_runnable(task))"),
    # 6.18（及 6.12）均无 android_vh_dm_bufio_shrink_scan_bypass：一加对 dm-bufio shrinker 的块 I/O UX 加速无处挂接
    ("sched/sched_assist/sa_blockio.c",
     "\tret = register_trace_android_vh_dm_bufio_shrink_scan_bypass(\n\t\t\tdm_bufio_shrink_scan_bypass_handler, NULL);\n",
     "\t(void)dm_bufio_shrink_scan_bypass_handler;\t/* op13: no such hook in 6.18 (scripts/oplus_fix.py) */\n"),
    ("sched/sched_assist/sa_blockio.c",
     "\tunregister_trace_android_vh_dm_bufio_shrink_scan_bypass(\n\t\t\tdm_bufio_shrink_scan_bypass_handler, NULL);\n",
     ""),
    # 6.18 中 binder 释放进程额外 work 列表的 hook 更名为 android_vh_binder_check_special_work
    # （参数及 binder_deferred_release() 触发点相同，一加 6.12 代码亦用此名）：缺少它会导致前台列表 work 泄漏
    ("ipc/binder_sched.c",
     "register_trace_android_vh_binder_release_special_work(",
     "register_trace_android_vh_binder_check_special_work(\t/* op13: 6.18's name */"),
    # 6.13 起 f2fs_write_checkpoint tracepoint 传入阶段枚举（fs/f2fs/f2fs.h enum f2fs_cp_phase）而非字符串：
    # 在回调内还原对应消息字符串
    ("io_metrics/f2fs_metrics.c",
     "#else\nstatic void cb_f2fs_write_checkpoint(void *ignore, struct super_block *sb,\n"
     "                                               int reason, const char *msg)\n"
     "#endif /* LINUX_VERSION_CODE <= KERNEL_VERSION(5, 15, 0) */\n{\n",
     "#else\nstatic void cb_f2fs_write_checkpoint(void *ignore, struct super_block *sb,\n"
     "                                               int reason, u16 phase)\t/* op13: 6.13+ */\n"
     "#endif /* LINUX_VERSION_CODE <= KERNEL_VERSION(5, 15, 0) */\n{\n"
     "    /* op13: CP_PHASE_START_BLOCK_OPS, _FINISH_BLOCK_OPS, _FINISH_CHECKPOINT (scripts/oplus_fix.py) */\n"
     "    const char *msg = phase == 0 ? \"start block_ops\" : phase == 2 ? \"finish checkpoint\" : \"finish block_ops\";\n"),
    # nxp-nci 通过未公开的一加模块调用 get_nfc_id 查询 NFC 芯片 ID；恢复下方被注释掉的一加旧实现，
    # 直接在本驱动内读取 ID GPIO
    ("nfc/i2c_drv.c",
     '                    gpio_value = get_nfc_id();\n                    pr_info("%s, final gpio_value = %d\\n", __func__, gpio_value);\n                    if (gpio_value == INVALID_ID) {\n                        for (int delay = 0; delay < 6; delay++) {\n                            msleep(500);\n                            gpio_value = get_nfc_id();\n                            if(gpio_value != INVALID_ID) {\n                                pr_info("retry times = %d\\n",delay);\n                                break;\n                            }\n                        }\n                        if(gpio_value == INVALID_ID) {\n                            err = -EINVAL;\n                        }\n                    }\n                    //err = nxp_nfc_get_gpio_value_three(dev, &gpio_value);\n',
     '                    /* op13: the ID read from its GPIO here, as OnePlus did before get_nfc_id(),\n                     * whose OnePlus module is not published (scripts/oplus_fix.py) */\n                    err = nxp_nfc_get_gpio_value_three(dev, &gpio_value);\n                    pr_info("%s, final gpio_value = %d\\n", __func__, gpio_value);\n'),
    ("nfc/i2c_drv.c",
     "#if 0\nstatic int nxp_nfc_get_gpio_value(struct device_node *np, int *gpio_value)\n",
     "#if 1\t/* op13: OnePlus' ID-GPIO readers, used again (scripts/oplus_fix.py) */\n"
     "static int nxp_nfc_get_gpio_value(struct device_node *np, int *gpio_value)\n"),
    # Droidspaces PID_NS 安全：sa_ddl 直接用 p->pid 索引 ddl_sdata[PID_MAX_DEFAULT] 且无越界检查，
    # PID namespace 中 PID 超过 PID_MAX_DEFAULT 时会触发 panic
    ("sched/sched_assist/sa_ddl.c",
     "void update_ddl_hit_history(struct task_struct *p)\n{\n\tif(p) {\n",
     "void update_ddl_hit_history(struct task_struct *p)\n{\n"
     "\tif (p && p->pid > 0 && p->pid < PID_MAX_DEFAULT) {\t/* droidspaces PID_NS bounds check */\n"),
    # Droidspaces PID_NS 安全：midas 用 find_task_by_vpid() 查找初始命名空间 tgid 并直接解引用
    # task->comm，在 PID namespace 中返回 NULL 引发空指针崩溃。
    # op13 上 oplus_bsp_midas 由 midas/v1_gki/midas_ioctl.c 构建（v2 在 6.18 无法编译），此处两份一并修补。
    ("midas/v1_gki/midas_ioctl.c",
     "\t\trcu_read_lock();\n"
     "\t\ttask = find_task_by_vpid(midas_mmap_buf.entrys[i].id[ID_TGID]);\n"
     "\t\trcu_read_unlock();\n"
     "\t\tstrncpy(midas_mmap_buf.entrys[i].tgid_name, task->comm, TASK_COMM_LEN);\n",
     "\t\t/* droidspaces PID_NS: group_leader is the exact TGID leader in every namespace */\n"
     "\t\trcu_read_lock();\n"
     "\t\ttask = p->group_leader ? p->group_leader : p;\n"
     "\t\tstrncpy(midas_mmap_buf.entrys[i].tgid_name, task->comm, TASK_COMM_LEN);\n"
     "\t\trcu_read_unlock();\n"),
    ("midas/v2/midas_cpu.c",
     "\t\trcu_read_lock();\n"
     "\t\ttask = find_task_by_vpid(buf->entrys[i].id[ID_TGID]);\n"
     "\t\trcu_read_unlock();\n"
     "\t\tstrncpy(buf->entrys[i].name[ID_TGID], task->comm, TASK_COMM_LEN);\n",
     "\t\t/* droidspaces PID_NS: group_leader is the exact TGID leader in every namespace */\n"
     "\t\trcu_read_lock();\n"
     "\t\ttask = p->group_leader ? p->group_leader : p;\n"
     "\t\tstrncpy(buf->entrys[i].name[ID_TGID], task->comm, TASK_COMM_LEN);\n"
     "\t\trcu_read_unlock();\n"),

    # ColorOS 蜂窝/网络共享（ovnet0/1/2）：OnePlusOSS 将 oplus_vnet.c 包裹在
    # `#if (LINUX_VERSION_CODE < KERNEL_VERSION(6, 1, 0))` 中，导致 6.18 仅编出空桩。
    # 此处重新启用，适配 6.18 的 rtnl_link_ops.newlink 与 sysctl，修正 nf_register_net_hook
    # 在 RCU 读锁外调用，并补充 IFLA_OVNET_PEER_V6 与 IPv6 收发以对齐 OPD2413 原厂 6.6。
    ("oplus_vnet/oplus_vnet.c",
     "#include <linux/spinlock.h>\n\n#if (LINUX_VERSION_CODE < KERNEL_VERSION(6, 1, 0))\n",
     "#include <linux/spinlock.h>\n"
     "#include <net/addrconf.h>\n"
     "#include <net/ipv6.h>\n"
     "#include <net/neighbour.h>\n\n"
     "/* op13: enabled on 6.18 with IPv6 peer support (scripts/oplus_fix.py) */\n"),
    ("oplus_vnet/oplus_vnet.c",
     "enum {\n"
     "\tIFLA_OVNET_UNSPEC,\n"
     "\tIFLA_OVNET_BIND,\n"
     "\tIFLA_OVNET_PEER,\n"
     "\t__IFLA_OVNET_MAX,\n"
     "};\n",
     "enum {\n"
     "\tIFLA_OVNET_UNSPEC,\n"
     "\tIFLA_OVNET_BIND,\n"
     "\tIFLA_OVNET_PEER,\n"
     "\tIFLA_OVNET_PEER_V6,\n"
     "\t__IFLA_OVNET_MAX,\n"
     "};\n"),
    ("oplus_vnet/oplus_vnet.c",
     "struct ovnet_dev_private {\n"
     "\tu32 bind_if;\n"
     "\tu32 peer_ip;\n"
     "\tstruct net_device *bind_dev;\n"
     "\tstruct nf_hook_ops nf_ops;\n"
     "};\n",
     "struct ovnet_dev_private {\n"
     "\tu32 bind_if;\n"
     "\tu32 peer_ip;\n"
     "\tstruct in6_addr peer_ip6;\n"
     "\tstruct net_device *bind_dev;\n"
     "\tstruct nf_hook_ops nf_ops;\n"
     "};\n"),
    ("oplus_vnet/oplus_vnet.c",
     "static int check_is_local_skb(struct sk_buff *skb, int dir, u32 peerip)\n"
     "{\n"
     "\tstruct iphdr *iph = NULL;\n"
     "\tstruct ipv6hdr *ipv6h = NULL;\n"
     "\tu32 mask = 0x00FFFFFF;\n"
     "\t/* struct udphdr *udph = NULL; */\n\n"
     "\tif (skb->protocol == htons(ETH_P_IP)) {\n"
     "\t\tiph = ip_hdr(skb);\n"
     "\t\tif (!iph) {\n"
     "\t\t\treturn 1;\n"
     "\t\t}\n"
     "\t\tif (dir) {\n"
     "\t\t\tif (((iph->daddr & mask) == (peerip & mask)) || (iph->daddr == 0xffffffff)) {\n"
     "\t\t\t\treturn 1;\n"
     "\t\t\t}\n"
     "\t\t} else {\n"
     "\t\t\tif (((iph->saddr & mask) == (peerip & mask)) || (iph->saddr == 0) || (iph->daddr == 0xffffffff)) {\n"
     "\t\t\t\treturn 1;\n"
     "\t\t\t}\n"
     "\t\t}\n"
     "\t\treturn 0;\n"
     "\t} else if (skb->protocol == htons(ETH_P_IPV6)) {\n"
     "\t\tipv6h = ipv6_hdr(skb);\n"
     "\t\tif (!ipv6h) {\n"
     "\t\t\treturn 1;\n"
     "\t\t}\n"
     "\t\t/* TODO: need to check v6 addr? */\n"
     "\t\treturn 1;\n"
     "\t} else {\n"
     "\t\treturn 1;\n"
     "\t}\n"
     "}\n\n\n"
     "static unsigned int ovnet_dev_ingress_hook(void *priv, struct sk_buff *skb, const struct nf_hook_state *state)\n"
     "{\n"
     "\tint ret = 0;\n"
     "\tint redirect_iif = 0;\n"
     "\tstruct net_device *rediret_dev = NULL;\n"
     "\tstruct ovnet_dev_private *private = NULL;\n\n"
     "\tlogi(\"cell_dev_ingress_hook enter!\");\n"
     "\tif (!s_enable) {\n"
     "\t\treturn NF_ACCEPT;\n"
     "\t}\n\n"
     "\tret = get_ovnet_if_by_org(skb->skb_iif, &redirect_iif);\n"
     "\tif (ret) {\n"
     "\t\treturn NF_ACCEPT;\n"
     "\t}\n\n"
     "\trcu_read_lock();\n"
     "\trediret_dev = dev_get_by_index_rcu(dev_net(skb->dev), redirect_iif);\n"
     "\tif (!rediret_dev) {\n"
     "\t\trcu_read_unlock();\n"
     "\t\tlogi(\"cannot find redirect device for %u\", redirect_iif);\n"
     "\t\treturn NF_ACCEPT;\n"
     "\t}\n\n"
     "\tprivate = netdev_priv(rediret_dev);\n"
     "\tif (check_is_local_skb(skb, 0, private->peer_ip)) {\n"
     "\t\tlogi(\"recv skb is local\");\n"
     "\t\trcu_read_unlock();\n"
     "\t\treturn NF_ACCEPT;\n"
     "\t}\n\n"
     "\tskb->dev = rediret_dev;\n"
     "\tskb->skb_iif = rediret_dev->ifindex;\n"
     "\tskb->dev->stats.rx_packets += 1;\n"
     "\tskb->dev->stats.rx_bytes += skb->len;\n"
     "\trcu_read_unlock();\n"
     "\tret = netif_receive_skb_core(skb);\n"
     "\tlogi(\"netif_receive_skb_core return %d\", ret);\n\n"
     "\treturn NF_STOLEN;\n"
     "}\n",
     "static int check_is_local_skb(struct sk_buff *skb, int dir, struct ovnet_dev_private *priv, struct net_device *ovnet_dev)\n"
     "{\n"
     "\tstruct iphdr *iph = NULL;\n"
     "\tstruct ipv6hdr *ipv6h = NULL;\n"
     "\tu32 mask = 0x00FFFFFF;\n"
     "\tu32 peerip = priv->peer_ip;\n\n"
     "\tif (skb->protocol == htons(ETH_P_IP)) {\n"
     "\t\tiph = ip_hdr(skb);\n"
     "\t\tif (!iph) {\n"
     "\t\t\treturn 1;\n"
     "\t\t}\n"
     "\t\tif (dir) {\n"
     "\t\t\tif (((iph->daddr & mask) == (peerip & mask)) || (iph->daddr == 0xffffffff)) {\n"
     "\t\t\t\treturn 1;\n"
     "\t\t\t}\n"
     "\t\t} else {\n"
     "\t\t\tif (((iph->saddr & mask) == (peerip & mask)) || (iph->saddr == 0) || (iph->daddr == 0xffffffff)) {\n"
     "\t\t\t\treturn 1;\n"
     "\t\t\t}\n"
     "\t\t}\n"
     "\t\treturn 0;\n"
     "\t} else if (skb->protocol == htons(ETH_P_IPV6)) {\n"
     "\t\tipv6h = ipv6_hdr(skb);\n"
     "\t\tif (!ipv6h) {\n"
     "\t\t\treturn 1;\n"
     "\t\t}\n"
     "\t\tif (dir) {\n"
     "\t\t\tint addr_type = ipv6_addr_type(&ipv6h->daddr);\n"
     "\t\t\tif (addr_type & (IPV6_ADDR_MULTICAST | IPV6_ADDR_LINKLOCAL))\n"
     "\t\t\t\treturn 1;\n"
     "\t\t\treturn 0;\n"
     "\t\t} else {\n"
     "\t\t\tstruct inet6_dev *idev;\n"
     "\t\t\tstruct inet6_ifaddr *ifa;\n"
     "\t\t\tif (ipv6h->daddr.s6_addr[0] == 0xff)\n"
     "\t\t\t\treturn 2;\n"
     "\t\t\tif (!ovnet_dev)\n"
     "\t\t\t\treturn 1;\n"
     "\t\t\tidev = __in6_dev_get(ovnet_dev);\n"
     "\t\t\tif (!idev)\n"
     "\t\t\t\treturn 1;\n"
     "\t\t\tread_lock_bh(&idev->lock);\n"
     "\t\t\tlist_for_each_entry(ifa, &idev->addr_list, if_list) {\n"
     "\t\t\t\tif (ipv6_addr_equal(&ifa->addr, &ipv6h->daddr)) {\n"
     "\t\t\t\t\tread_unlock_bh(&idev->lock);\n"
     "\t\t\t\t\treturn 0;\n"
     "\t\t\t\t}\n"
     "\t\t\t}\n"
     "\t\t\tread_unlock_bh(&idev->lock);\n"
     "\t\t\treturn 1;\n"
     "\t\t}\n"
     "\t} else if (skb->protocol == htons(ETH_P_ARP) || skb->protocol == htons(ETH_P_RARP)) {\n"
     "\t\treturn 2;\n"
     "\t} else {\n"
     "\t\treturn 1;\n"
     "\t}\n"
     "}\n\n\n"
     "static unsigned int ovnet_dev_ingress_hook(void *priv, struct sk_buff *skb, const struct nf_hook_state *state)\n"
     "{\n"
     "\tint ret = 0;\n"
     "\tint local = 1;\n"
     "\tu32 redirect_iif = 0;\n"
     "\tstruct net_device *rediret_dev = NULL;\n"
     "\tstruct ovnet_dev_private *private = NULL;\n\n"
     "\tlogi(\"cell_dev_ingress_hook enter!\");\n"
     "\tif (!s_enable) {\n"
     "\t\treturn NF_ACCEPT;\n"
     "\t}\n\n"
     "\tret = get_ovnet_if_by_org(skb->skb_iif, &redirect_iif);\n"
     "\tif (ret) {\n"
     "\t\treturn NF_ACCEPT;\n"
     "\t}\n\n"
     "\trcu_read_lock();\n"
     "\trediret_dev = dev_get_by_index_rcu(dev_net(skb->dev), redirect_iif);\n"
     "\tif (!rediret_dev) {\n"
     "\t\trcu_read_unlock();\n"
     "\t\tlogi(\"cannot find redirect device for %u\", redirect_iif);\n"
     "\t\treturn NF_ACCEPT;\n"
     "\t}\n\n"
     "\tprivate = netdev_priv(rediret_dev);\n"
     "\tlocal = check_is_local_skb(skb, 0, private, rediret_dev);\n"
     "\tif (local == 1) {\n"
     "\t\tlogi(\"recv skb is local\");\n"
     "\t\trcu_read_unlock();\n"
     "\t\treturn NF_ACCEPT;\n"
     "\t}\n"
     "\tif (local == 2) {\n"
     "\t\tstruct sk_buff *nskb = skb_copy(skb, GFP_ATOMIC);\n"
     "\t\tif (nskb) {\n"
     "\t\t\tnskb->dev = rediret_dev;\n"
     "\t\t\tnskb->skb_iif = rediret_dev->ifindex;\n"
     "\t\t\trediret_dev->stats.rx_packets += 1;\n"
     "\t\t\trediret_dev->stats.rx_bytes += nskb->len;\n"
     "\t\t\trcu_read_unlock();\n"
     "\t\t\tret = netif_receive_skb_core(nskb);\n"
     "\t\t\tlogi(\"netif_receive_skb_core copy return %d\", ret);\n"
     "\t\t\treturn NF_ACCEPT;\n"
     "\t\t}\n"
     "\t\trcu_read_unlock();\n"
     "\t\treturn NF_ACCEPT;\n"
     "\t}\n\n"
     "\tskb->dev = rediret_dev;\n"
     "\tskb->skb_iif = rediret_dev->ifindex;\n"
     "\tskb->dev->stats.rx_packets += 1;\n"
     "\tskb->dev->stats.rx_bytes += skb->len;\n"
     "\trcu_read_unlock();\n"
     "\tret = netif_receive_skb_core(skb);\n"
     "\tlogi(\"netif_receive_skb_core return %d\", ret);\n\n"
     "\treturn NF_STOLEN;\n"
     "}\n"),
    ("oplus_vnet/oplus_vnet.c",
     "static netdev_tx_t ovnet_xmit(struct sk_buff *skb, struct net_device *dev)\n"
     "{\n"
     "\tint ret = 0;\n"
     "\tstruct ovnet_dev_private *private = netdev_priv(dev);\n"
     "\tstruct net_device *org_dev = NULL;\n"
     "\tstruct iphdr *iph = NULL;\n"
     "\tint is_local_ip = 0;\n"
     "\tu32 xmit_dst_ip = 0;\n\n"
     "\tlogi(\"ovnet_xmit start! %d\", dev->ifindex);\n"
     "\tif (skb->protocol != htons(ETH_P_IP)) {\n"
     "\t\tlogi(\"ovnet_xmit start! protocol not support %d\", skb->protocol);\n"
     "\t\treturn NETDEV_TX_OK;\n"
     "\t}\n"
     "\tiph = ip_hdr(skb);\n\n"
     "\torg_dev = private->bind_dev;\n"
     "\tif (!org_dev) {\n"
     "\t\tdev_kfree_skb(skb);\n"
     "\t\tdev->stats.tx_dropped++;\n"
     "\t\tlogi(\"cannot find out device! %d\", dev->ifindex);\n"
     "\t\treturn NETDEV_TX_OK;\n"
     "\t}\n\n"
     "\tis_local_ip = check_is_local_skb(skb, 1, private->peer_ip);\n"
     "\tif (is_local_ip) {\n"
     "\t\tlogi(\"warn: local packet send to this device\");\n"
     "\t\txmit_dst_ip = iph->daddr;\n"
     "\t} else {\n"
     "\t\tdev->stats.tx_packets += 1;\n"
     "\t\tdev->stats.tx_bytes += skb->len;\n"
     "\t\txmit_dst_ip = private->peer_ip;\n"
     "\t}\n\n"
     "\tskb->dev = org_dev;\n"
     "\tret = neigh_xmit(NEIGH_ARP_TABLE, skb->dev, &xmit_dst_ip, skb);\n"
     "\tlogi(\"ovnet_xmit skb %s return %d\", skb->dev->name, ret);\n\n"
     "\treturn NETDEV_TX_OK;\n"
     "}\n",
     "static netdev_tx_t ovnet_xmit(struct sk_buff *skb, struct net_device *dev)\n"
     "{\n"
     "\tint ret = 0;\n"
     "\tstruct ovnet_dev_private *private = netdev_priv(dev);\n"
     "\tstruct net_device *org_dev = NULL;\n"
     "\tint is_local_ip = 0;\n\n"
     "\tlogi(\"ovnet_xmit start! ifindex %d, protocol 0x%x\", dev->ifindex, ntohs(skb->protocol));\n"
     "\tif (skb->protocol != htons(ETH_P_IP) && skb->protocol != htons(ETH_P_IPV6)) {\n"
     "\t\tlogi(\"protocol invalid! 0x%x\", ntohs(skb->protocol));\n"
     "\t\tdev_kfree_skb(skb);\n"
     "\t\treturn NETDEV_TX_OK;\n"
     "\t}\n\n"
     "\torg_dev = private->bind_dev;\n"
     "\tif (!org_dev) {\n"
     "\t\tdev_kfree_skb(skb);\n"
     "\t\tdev->stats.tx_dropped++;\n"
     "\t\tlogi(\"cannot find out device! %d\", dev->ifindex);\n"
     "\t\treturn NETDEV_TX_OK;\n"
     "\t}\n\n"
     "\tis_local_ip = check_is_local_skb(skb, 1, private, dev);\n"
     "\tif (!is_local_ip) {\n"
     "\t\tdev->stats.tx_packets += 1;\n"
     "\t\tdev->stats.tx_bytes += skb->len;\n"
     "\t} else {\n"
     "\t\tlogi(\"warn: local packet send to this device\");\n"
     "\t}\n\n"
     "\tskb->dev = org_dev;\n"
     "\tif (skb->protocol == htons(ETH_P_IP)) {\n"
     "\t\tu32 xmit_dst_ip = is_local_ip ? ip_hdr(skb)->daddr : private->peer_ip;\n"
     "\t\tret = neigh_xmit(NEIGH_ARP_TABLE, skb->dev, &xmit_dst_ip, skb);\n"
     "\t} else {\n"
     "\t\tstruct in6_addr xmit_dst_ip6 = is_local_ip ? ipv6_hdr(skb)->daddr : private->peer_ip6;\n"
     "\t\tret = neigh_xmit(NEIGH_ND_TABLE, skb->dev, &xmit_dst_ip6, skb);\n"
     "\t}\n"
     "\tlogi(\"ovnet_xmit skb %s return %d\", skb->dev->name, ret);\n\n"
     "\treturn NETDEV_TX_OK;\n"
     "}\n"),
    ("oplus_vnet/oplus_vnet.c",
     "\trcu_read_lock();\n"
     "\tbind_dev = dev_get_by_index_rcu(net, ifindex);\n"
     "\tif(!bind_dev) {\n"
     "\t\trcu_read_unlock();\n"
     "\t\tlogk(\"get dev failed!\");\n"
     "\t\treturn -1;\n"
     "\t}\n\n"
     "\tlogk(\"register_dev_ingress enter %s -> %s\", dev->name, bind_dev->name);\n"
     "\tprivate->nf_ops.dev = bind_dev;\n"
     "\tprivate->nf_ops.hook = ovnet_dev_ingress_hook;\n"
     "\tprivate->nf_ops.pf = NFPROTO_NETDEV;\n"
     "\tprivate->nf_ops.hooknum = NF_NETDEV_INGRESS;\n"
     "\tprivate->nf_ops.priority = NF_IP_PRI_FILTER + 1;\n\n"
     "\tret = nf_register_net_hook(&init_net, &private->nf_ops);\n"
     "\tif(ret) {\n"
     "\t\tlogk(\"nf_register_net_hook failed! %d \", ret);\n"
     "\t} else {\n"
     "\t\tlogk(\"nf_register_net_hook succ\");\n"
     "\t\tdev_hold(bind_dev);\n"
     "\t\tprivate->bind_dev = bind_dev;\n"
     "\t}\n"
     "\trcu_read_unlock();\n",
     "\tbind_dev = dev_get_by_index(net, ifindex);\n"
     "\tif (!bind_dev) {\n"
     "\t\tlogk(\"get dev failed!\");\n"
     "\t\treturn -1;\n"
     "\t}\n\n"
     "\tlogk(\"register_dev_ingress enter %s -> %s\", dev->name, bind_dev->name);\n"
     "\tprivate->nf_ops.dev = bind_dev;\n"
     "\tprivate->nf_ops.hook = ovnet_dev_ingress_hook;\n"
     "\tprivate->nf_ops.pf = NFPROTO_NETDEV;\n"
     "\tprivate->nf_ops.hooknum = NF_NETDEV_INGRESS;\n"
     "\tprivate->nf_ops.priority = NF_IP_PRI_FILTER + 1;\n\n"
     "\tret = nf_register_net_hook(&init_net, &private->nf_ops);\n"
     "\tif (ret) {\n"
     "\t\tlogk(\"nf_register_net_hook failed! %d \", ret);\n"
     "\t\tdev_put(bind_dev);\n"
     "\t} else {\n"
     "\t\tlogk(\"nf_register_net_hook succ\");\n"
     "\t\tprivate->bind_dev = bind_dev;\n"
     "\t}\n"),
    ("oplus_vnet/oplus_vnet.c",
     "\tif (private->bind_dev) {\n"
     "\t\tlogk(\"unregister net hook! %s\", private->bind_dev->name);\n"
     "\t\trcu_read_lock();\n"
     "\t\tnf_unregister_net_hook(&init_net, &private->nf_ops);\n"
     "\t\tmemset(&private->nf_ops, 0, sizeof(private->nf_ops));\n"
     "\t\tdev_put(private->bind_dev);\n"
     "\t\tprivate->bind_dev = NULL;\n"
     "\t\trcu_read_unlock();\n",
     "\tif (private->bind_dev) {\n"
     "\t\tlogk(\"unregister net hook! %s\", private->bind_dev->name);\n"
     "\t\tnf_unregister_net_hook(&init_net, &private->nf_ops);\n"
     "\t\tmemset(&private->nf_ops, 0, sizeof(private->nf_ops));\n"
     "\t\tdev_put(private->bind_dev);\n"
     "\t\tprivate->bind_dev = NULL;\n"),
    ("oplus_vnet/oplus_vnet.c",
     "static int ovnet_newlink(struct net *src_net, struct net_device *dev, struct nlattr *tb[], struct nlattr *data[], struct netlink_ext_ack *extack)\n"
     "{\n"
     "\tstruct ovnet_dev_private *private = netdev_priv(dev);\n"
     "\tint ret = 0;\n",
     "static int ovnet_newlink(struct net_device *dev, struct rtnl_newlink_params *params, struct netlink_ext_ack *extack)\n"
     "{\n"
     "\tstruct nlattr **tb = params->tb;\n"
     "\tstruct nlattr **data = params->data;\n"
     "\tstruct ovnet_dev_private *private = netdev_priv(dev);\n"
     "\tint ret = 0;\n"),
    ("oplus_vnet/oplus_vnet.c",
     "\tif (data[IFLA_OVNET_PEER]) {\n"
     "\t\tprivate->peer_ip = nla_get_u32(data[IFLA_OVNET_PEER]);\n"
     "\t\tlogk(\"recv peer addr %u\", private->peer_ip);\n"
     "\t}\n\n"
     "\treturn 0;\n"
     "}\n",
     "\tif (data[IFLA_OVNET_PEER]) {\n"
     "\t\tprivate->peer_ip = nla_get_u32(data[IFLA_OVNET_PEER]);\n"
     "\t\tlogk(\"recv peer addr %x\", private->peer_ip);\n"
     "\t}\n"
     "\tif (data[IFLA_OVNET_PEER_V6]) {\n"
     "\t\tnla_memcpy(&private->peer_ip6, data[IFLA_OVNET_PEER_V6], sizeof(struct in6_addr));\n"
     "\t\tlogk(\"recv peer v6 addr %pI6c\", &private->peer_ip6);\n"
     "\t}\n\n"
     "\treturn 0;\n"
     "}\n"),
    ("oplus_vnet/oplus_vnet.c",
     "static size_t ovnet_get_size(const struct net_device *dev)\n"
     "{\n"
     "\treturn nla_total_size(sizeof(u32)) + nla_total_size(sizeof(u32));\n"
     "}\n\n"
     "static int ovnet_fillinfo(struct sk_buff *skb, const struct net_device *dev)\n"
     "{\n"
     "\tstruct ovnet_dev_private *private = netdev_priv(dev);\n\n"
     "\tif (nla_put_u32(skb, IFLA_OVNET_BIND, private->bind_if)) {\n"
     "\t\tgoto nla_put_failure;\n"
     "\t}\n"
     "\tif (nla_put_u32(skb, IFLA_OVNET_PEER, private->peer_ip)) {\n"
     "\t\tgoto nla_put_failure;\n"
     "\t}\n"
     "\treturn 0;\n"
     "nla_put_failure:\n"
     "\treturn -EMSGSIZE;\n"
     "}\n\n\n"
     "static const struct nla_policy ovnet_nl_policy[IFLA_OVNET_MAX + 1] = {\n"
     "\t[IFLA_OVNET_BIND] = { .type = NLA_U32 },\n"
     "\t[IFLA_OVNET_PEER] = { .type = NLA_U32 },\n"
     "};\n",
     "static size_t ovnet_get_size(const struct net_device *dev)\n"
     "{\n"
     "\treturn nla_total_size(sizeof(u32)) + nla_total_size(sizeof(u32)) + nla_total_size(sizeof(struct in6_addr));\n"
     "}\n\n"
     "static int ovnet_fillinfo(struct sk_buff *skb, const struct net_device *dev)\n"
     "{\n"
     "\tstruct ovnet_dev_private *private = netdev_priv(dev);\n\n"
     "\tif (nla_put_u32(skb, IFLA_OVNET_BIND, private->bind_if)) {\n"
     "\t\tgoto nla_put_failure;\n"
     "\t}\n"
     "\tif (nla_put_u32(skb, IFLA_OVNET_PEER, private->peer_ip)) {\n"
     "\t\tgoto nla_put_failure;\n"
     "\t}\n"
     "\tif (nla_put(skb, IFLA_OVNET_PEER_V6, sizeof(struct in6_addr), &private->peer_ip6)) {\n"
     "\t\tgoto nla_put_failure;\n"
     "\t}\n"
     "\treturn 0;\n"
     "nla_put_failure:\n"
     "\treturn -EMSGSIZE;\n"
     "}\n\n\n"
     "static const struct nla_policy ovnet_nl_policy[IFLA_OVNET_MAX + 1] = {\n"
     "\t[IFLA_OVNET_BIND] = { .type = NLA_U32 },\n"
     "\t[IFLA_OVNET_PEER] = { .type = NLA_U32 },\n"
     "\t[IFLA_OVNET_PEER_V6] = { .type = NLA_BINARY, .len = sizeof(struct in6_addr) },\n"
     "};\n"),
    ("oplus_vnet/oplus_vnet.c",
     "\t{\n"
     "\t\t.procname = \"enable\",\n"
     "\t\t.data = &s_enable,\n"
     "\t\t.maxlen = sizeof(int),\n"
     "\t\t.mode = 0644,\n"
     "\t\t.proc_handler = proc_dointvec,\n"
     "\t},\n"
     "\t{}\n"
     "};\n",
     "\t{\n"
     "\t\t.procname = \"enable\",\n"
     "\t\t.data = &s_enable,\n"
     "\t\t.maxlen = sizeof(int),\n"
     "\t\t.mode = 0644,\n"
     "\t\t.proc_handler = proc_dointvec,\n"
     "\t},\n"
     "};\n"),
    ("oplus_vnet/oplus_vnet.c",
     "\trtnl_lock();\n"
     "\tret = __rtnl_link_register(&ovnet_link_ops);\n"
     "\tif (ret) {\n"
     "\t\trtnl_unlock();\n"
     "\t\tlogk(\"rtnl_link_register failed! %d\", ret);\n"
     "\t\treturn -1;\n"
     "\t}\n"
     "\tret = init_ovnet_dev_all();\n"
     "\tif (ret) {\n"
     "\t\t__rtnl_link_unregister(&ovnet_link_ops);\n"
     "\t\trtnl_unlock();\n"
     "\t\tlogk(\"init default ovnet device failed! %d\", ret);\n"
     "\t\treturn -1;\n"
     "\t}\n"
     "\trtnl_unlock();\n",
     "\tret = rtnl_link_register(&ovnet_link_ops);\n"
     "\tif (ret) {\n"
     "\t\tlogk(\"rtnl_link_register failed! %d\", ret);\n"
     "\t\treturn -1;\n"
     "\t}\n"
     "\trtnl_lock();\n"
     "\tret = init_ovnet_dev_all();\n"
     "\trtnl_unlock();\n"
     "\tif (ret) {\n"
     "\t\trtnl_link_unregister(&ovnet_link_ops);\n"
     "\t\tlogk(\"init default ovnet device failed! %d\", ret);\n"
     "\t\treturn -1;\n"
     "\t}\n"),
    ("oplus_vnet/oplus_vnet.c",
     "module_init(ovnet_dev_init);\n"
     "module_exit(ovnet_dev_fini);\n"
     "#endif\n"
     "MODULE_LICENSE(\"GPL\");\n",
     "module_init(ovnet_dev_init);\n"
     "module_exit(ovnet_dev_fini);\n"
     "MODULE_LICENSE(\"GPL\");\n"),
    # GSI（IPA DMA 引擎）：硬件向某通道或事件环上报错误时会调用其 error 回调——若该通道/环未分配，
    # 则会跳转到 NULL。test-72 开机 12.7s modem 数据通道拉起时因此 panic："err_type=2 ee=0 idx=0 code=1"
    # （IPA 5.5 上未打开的通道 0 USB_PROD 出现非法 TRE），gsi_handle_glob_err 跳入空 err_cb。
    # 改为打印错误并忽略
    ("msm/gsi/gsi.c",
     "\t\tch->props.err_cb(&chan_notify);\n",
     "\t\tif (ch->props.err_cb)\t/* op13: none on a channel not allocated (scripts/oplus_fix.py) */\n"
     "\t\t\tch->props.err_cb(&chan_notify);\n"
     "\t\telse\n\t\t\tGSIERR(\"ch %u not allocated: error 0x%x ignored\\n\", log->virt_idx, err);\n"),
    ("msm/gsi/gsi.c",
     "\t\tev->props.err_cb(&evt_notify);\n",
     "\t\tif (ev->props.err_cb)\t/* op13: none on a ring not allocated (scripts/oplus_fix.py) */\n"
     "\t\t\tev->props.err_cb(&evt_notify);\n"
     "\t\telse\n\t\t\tGSIERR(\"ev %u not allocated: error 0x%x ignored\\n\", log->virt_idx, err);\n"),
    # OnePlus 13 自带 datarmnet-ext（经混淆；参考仓 k618_tp_fix.py 规则仅匹配 OnePlus 15 未混淆源码）：
    # 此前 rmnet_shs 与 rmnet_perf 编不过而退用 OnePlus 15 版本（直至 test-78），后者 /proc/shs 仅有
    # rmnet_shs_global，而原厂 shsusrd 需要映射 rmnet_shs_caps/flows/fflows/netdev 导致反复重连。
    # 保留原换行。源自 walunt236/op13_kernel_6.18（a4b0ea7，rmnet_shs）。
    # 6.18 起 softnet_data 的 atomic_t dropped 改为 struct numa_drop_counters drop_counters，
    # 按 net/core/dev.c 改用 numa_drop_add()
    ("datarmnet-ext/shs/rmnet_shs_main.c",
     "rps_input_queue_head_incr(DATARMNETe95ad852b4);atomic_inc(&DATARMNETe95ad852b4->\ndropped);",
     "rps_input_queue_head_incr(DATARMNETe95ad852b4);numa_drop_add(&DATARMNETe95ad852b4->\ndrop_counters,1);"),
    # 6.18 移除已建立套接字查找函数的 hashinfo 参数（表改由 netns 持有）
    ("datarmnet-ext/perf/rmnet_perf_tcp.c",
     "inet_lookup_established(net,&tcp_hashinfo,DATARMNET3396919a68->",
     "inet_lookup_established(net,DATARMNET3396919a68->"),
    ("datarmnet-ext/perf/rmnet_perf_tcp.c",
     "__inet6_lookup_established(net,&\ntcp_hashinfo,&DATARMNET3396919a68->",
     "__inet6_lookup_established(net,\n&DATARMNET3396919a68->"),
    # 其余原本在 6.18 编译失败而被 OnePlus 15 版本替代的 OnePlus 13 模块
    # （walunt236/op13_kernel_6.18，f522388）：
    # mm_osvelte：6.18 不再导出 do_send_sig_info——且 OnePlus 13 的 zram_opt、uxmem_opt 等均链接本版
    # mm_osvelte，混用 OnePlus 15 版会造成两树混编。对线程组调用 kill_pid(..., priv=1) 等价于
    # do_send_sig_info(..., PIDTYPE_TGID)
    ("mm_osvelte/lowmem-dbg.c",
     "\t\tdo_send_sig_info(SIGABRT, SEND_SIG_PRIV, bad_process, PIDTYPE_TGID);\n",
     "\t\t/* op13: do_send_sig_info is not exported on 6.18; the same TGID-wide, privileged send */\n"
     "\t\tkill_pid(task_tgid(bad_process), SIGABRT, 1);\n"),
    # shutdown_detect：OnePlus 15 版本缺少 102/103 触发命令、上次关机记录恢复与高温老化防护。
    # 6.10 起移除 bd_inode，块设备 inode 改由 bd_mapping->host 获取（OnePlus 15 6.12 副本已如此，自动跳过）
    ("shutdown_detect/shutdown_detect.c",
     "\tdev_map_file.f_mapping = bdev->bd_inode->i_mapping;\n"
     "\tdev_map_file.f_flags = O_DSYNC | __O_SYNC | O_NOATIME;\n"
     "\tdev_map_file.f_inode = bdev->bd_inode;\n",
     "\t/* op13: no bd_inode since 6.10 -- the bdev inode is bd_mapping's host */\n"
     "\tdev_map_file.f_mapping = bdev->bd_mapping->host->i_mapping;\n"
     "\tdev_map_file.f_flags = O_DSYNC | __O_SYNC | O_NOATIME;\n"
     "\tdev_map_file.f_inode = bdev->bd_mapping->host;\n",
     "bdev_file_open_by_dev(dev, BLK_OPEN_READ | BLK_OPEN_WRITE | BLK_OPEN_EXCL, THIS_MODULE, NULL)"),
]

HMBIRD_EDITS = [
    ("sched/sched_assist/sa_common.h",
     "static inline bool test_task_is_fair(struct task_struct *task)\n{\n"
     "\tDEBUG_BUG_ON(!task);\n\n"
     "\t/* valid CFS priority is MAX_RT_PRIO..MAX_PRIO-1 */\n",
     "#ifdef CONFIG_SCHED_CLASS_EXT\n"
     "extern const struct sched_class ext_sched_class;\n"
     "#endif\n"
     "static inline bool test_task_is_fair(struct task_struct *task)\n{\n"
     "\tDEBUG_BUG_ON(!task);\n\n"
     "#ifdef CONFIG_SCHED_CLASS_EXT\n"
     "\tif (unlikely(task->sched_class == &ext_sched_class))\n"
     "\t\treturn false;\n"
     "#endif\n"
     "\t/* valid CFS priority is MAX_RT_PRIO..MAX_PRIO-1 */\n"),
]

# HybridSwap memcg v2 迁移（OP13_MEMCG_V2=1，CONFIG_MEMCG_V1=n）：
# - 在 cgroup v2 默认层级注册 HybridSwap 与 swapd/ezreclaimd 的 memory.* cftypes
#   （cgroup_add_dfl_cftypes），并在初始化失败或模块卸载时干净注销。
# - 在 ub_ufs2zram_ratio 与 swapd_single_memcg_param 写入路径中为既有的 v2 memcg（root_mem_cgroup、
#   /sys/fs/cgroup/apps）延迟分配 memcg_hybs_t，在 hybridswap_cache_alloc 中防御并发延迟分配，
#   并避免 force_shrink_batch 日志输出时发生 NULL 解引用。
# 同时兼容 mods8750（OnePlus 13）与 mods8850（OnePlus 15 回退）两棵源码树。
_SWAPD_SINGLE_MEMCG_PARAM_OLD = (
    "\tmemcg_hybs_t *hybs = MEMCGRP_ITEM_DATA(memcg);\n\n"
    "\tif (!hybs)\n"
    "\t\treturn -EINVAL;\n\n"
    "\tbuf = strstrip(buf);\n\n"
    "\tif (sscanf(buf, \"%u %u %u\", &ub_mem2zram_ratio, &ub_zram2ufs_ratio,\n"
    "\t\t\t\t&refault_threshold) != 3)\n"
    "\t\treturn -EINVAL;\n\n"
    "\tif (ub_mem2zram_ratio > MAX_RATIO || ub_zram2ufs_ratio > MAX_RATIO)\n"
    "\t\treturn -EINVAL;\n"
)
_SWAPD_SINGLE_MEMCG_PARAM_NEW = (
    "\tmemcg_hybs_t *hybs = MEMCGRP_ITEM_DATA(memcg);\n\n"
    "\tbuf = strstrip(buf);\n\n"
    "\tif (sscanf(buf, \"%u %u %u\", &ub_mem2zram_ratio, &ub_zram2ufs_ratio,\n"
    "\t\t\t\t&refault_threshold) != 3)\n"
    "\t\treturn -EINVAL;\n\n"
    "\tif (ub_mem2zram_ratio > MAX_RATIO || ub_zram2ufs_ratio > MAX_RATIO)\n"
    "\t\treturn -EINVAL;\n\n"
    "\t/* op13: OP13_MEMCG_V2=1 (scripts/oplus_fix.py): pre-existing v2 memcg lazy alloc */\n"
    "\tif (unlikely(!hybs)) {\n"
    "\t\thybs = hybridswap_cache_alloc(memcg, false, false);\n"
    "\t\tif (!hybs)\n"
    "\t\t\treturn -EINVAL;\n"
    "\t}\n"
)

MEMCG_V2_EDITS = [
    ("hybridswap/hybridmain.c",
     "\tret = cgroup_add_legacy_cftypes(&memory_cgrp_subsys,\n"
     "\t\t\tmem_cgroup_hybridswap_legacy_files);\n",
     "\t/* op13: OP13_MEMCG_V2=1 (scripts/oplus_fix.py) */\n"
     "\tret = cgroup_add_dfl_cftypes(&memory_cgrp_subsys,\n"
     "\t\t\tmem_cgroup_hybridswap_legacy_files);\n"),
    ("hybridswap/hybridmain.c",
     "\tret = cgroup_add_legacy_cftypes(&memory_cgrp_subsys,\n"
     "\t\t\thybridswapd_ops->memcg_legacy_files);\n",
     "\t/* op13: OP13_MEMCG_V2=1 (scripts/oplus_fix.py) */\n"
     "\tret = cgroup_add_dfl_cftypes(&memory_cgrp_subsys,\n"
     "\t\t\thybridswapd_ops->memcg_legacy_files);\n"),
    ("hybridswap/hybridmain.c",
     "fail_out:\n"
     "#ifdef CONFIG_HYBRIDSWAP_SWAPD\n"
     "\thybridswapd_ops->pre_deinit();\n"
     "\tkfree(hybridswapd_ops);\n"
     "#endif\n"
     "error_out:\n"
     "\tif (hybridswap_cache) {\n"
     "\t\tkmem_cache_destroy(hybridswap_cache);\n"
     "\t\thybridswap_cache = NULL;\n"
     "\t}\n"
     "\treturn ret;\n"
     "}\n\n"
     "void __exit hybridswap_exit(void)\n"
     "{\n"
     "\tunregister_all_hook();\n\n"
     "#ifdef CONFIG_HYBRIDSWAP_SWAPD\n"
     "\thybridswapd_ops->pre_deinit();\n"
     "#endif\n\n"
     "\tif (hybridswap_cache) {\n"
     "\t\tkmem_cache_destroy(hybridswap_cache);\n"
     "\t\thybridswap_cache = NULL;\n"
     "\t}\n"
     "}\n",
     "fail_out:\n"
     "#ifdef CONFIG_HYBRIDSWAP_SWAPD\n"
     "\t/* op13: OP13_MEMCG_V2=1 (scripts/oplus_fix.py) */\n"
     "\tcgroup_rm_cftypes(hybridswapd_ops->memcg_legacy_files);\n"
     "\thybridswapd_ops->pre_deinit();\n"
     "\tkfree(hybridswapd_ops);\n"
     "#endif\n"
     "error_out:\n"
     "\tcgroup_rm_cftypes(mem_cgroup_hybridswap_legacy_files);\n"
     "\tif (hybridswap_cache) {\n"
     "\t\tkmem_cache_destroy(hybridswap_cache);\n"
     "\t\thybridswap_cache = NULL;\n"
     "\t}\n"
     "\treturn ret;\n"
     "}\n\n"
     "void __exit hybridswap_exit(void)\n"
     "{\n"
     "\tunregister_all_hook();\n\n"
     "#ifdef CONFIG_HYBRIDSWAP_SWAPD\n"
     "\t/* op13: OP13_MEMCG_V2=1 (scripts/oplus_fix.py) */\n"
     "\tif (hybridswapd_ops) {\n"
     "\t\tcgroup_rm_cftypes(hybridswapd_ops->memcg_legacy_files);\n"
     "\t\thybridswapd_ops->pre_deinit();\n"
     "\t}\n"
     "#endif\n"
     "\tcgroup_rm_cftypes(mem_cgroup_hybridswap_legacy_files);\n\n"
     "\tif (hybridswap_cache) {\n"
     "\t\tkmem_cache_destroy(hybridswap_cache);\n"
     "\t\thybridswap_cache = NULL;\n"
     "\t}\n"
     "}\n"),
    ("hybridswap/hybridmain.c",
     "\tif (memcg->android_oem_data1[0])\n"
     "\t\tBUG();\n\n"
     "\tif (atomic)\n",
     "\t/* op13: OP13_MEMCG_V2=1 (scripts/oplus_fix.py): safe under concurrent lazy alloc */\n"
     "\tif (memcg->android_oem_data1[0])\n"
     "\t\treturn (memcg_hybs_t *)memcg->android_oem_data1[0];\n\n"
     "\tif (atomic)\n"),
    ("hybridswap/hybridmain.c",
     "\tlog_warn(\"%s try to reclaim %lu pages and reclaim %lu pages option: %d\\n\",\n"
     "\t\t MEMCGRP_ITEM(memcg, name), nr_need_reclaim, *nr_reclaimed, reclaim_options);\n",
     "\t/* op13: OP13_MEMCG_V2=1 (scripts/oplus_fix.py): pre-existing v2 memcg may lack hybs */\n"
     "\tlog_warn(\"%s try to reclaim %lu pages and reclaim %lu pages option: %d\\n\",\n"
     "\t\t MEMCGRP_ITEM_DATA(memcg) ? MEMCGRP_ITEM(memcg, name) : \"null\",\n"
     "\t\t nr_need_reclaim, *nr_reclaimed, reclaim_options);\n"),
    ("hybridswap/hybridmain.c",
     "static int mem_cgroup_ub_ufs2zram_ratio_write(struct cgroup_subsys_state *css,\n"
     "\t\tstruct cftype *cft, s64 val)\n"
     "{\n"
     "\tstruct mem_cgroup *memcg = mem_cgroup_from_css(css);\n\n"
     "\tif (!MEMCGRP_ITEM_DATA(memcg))\n"
     "\t\treturn -EPERM;\n\n"
     "\tif (val > MAX_RATIO || val < MIN_RATIO)\n"
     "\t\treturn -EINVAL;\n\n"
     "\tatomic64_set(&MEMCGRP_ITEM(memcg, ub_ufs2zram_ratio), val);\n\n"
     "\treturn 0;\n"
     "}\n",
     "static int mem_cgroup_ub_ufs2zram_ratio_write(struct cgroup_subsys_state *css,\n"
     "\t\tstruct cftype *cft, s64 val)\n"
     "{\n"
     "\tstruct mem_cgroup *memcg = mem_cgroup_from_css(css);\n"
     "\tmemcg_hybs_t *hybs = MEMCGRP_ITEM_DATA(memcg);\n\n"
     "\tif (val > MAX_RATIO || val < MIN_RATIO)\n"
     "\t\treturn -EINVAL;\n\n"
     "\t/* op13: OP13_MEMCG_V2=1 (scripts/oplus_fix.py): pre-existing v2 memcg lazy alloc */\n"
     "\tif (unlikely(!hybs)) {\n"
     "\t\thybs = hybridswap_cache_alloc(memcg, false, false);\n"
     "\t\tif (!hybs)\n"
     "\t\t\treturn -EINVAL;\n"
     "\t}\n\n"
     "\tatomic64_set(&hybs->ub_ufs2zram_ratio, val);\n\n"
     "\treturn 0;\n"
     "}\n"),
    ("hybridswap/hybridswapd.c", _SWAPD_SINGLE_MEMCG_PARAM_OLD, _SWAPD_SINGLE_MEMCG_PARAM_NEW),
    ("hybridswap/ezreclaimd.c", _SWAPD_SINGLE_MEMCG_PARAM_OLD, _SWAPD_SINGLE_MEMCG_PARAM_NEW),
    ("hybridswap/hybrid_compat.h", _SWAPD_SINGLE_MEMCG_PARAM_OLD, _SWAPD_SINGLE_MEMCG_PARAM_NEW),
]


# 全局扫描：将一加多个模块共享的顶层 /proc 目录（/proc/oplus_mem，以及 task_sched、task_cpustats、
# task_load 下不同宏名对应的 /proc/task_info）改用内核提供的 op13_proc_mkdir_shared()
# （见 tools/prep_common.sh），避免重复 proc_mkdir() 触发 WARN（test-70：每次开机 6 条堆栈）并返回 NULL
SWEEPS = [
    (re.compile(r'\bproc_mkdir\(\s*("oplus_mem"|"task_info"|SCHED_INFO_DIR|TASK_CPUSTATS_FILE|RUNTIME_DIR)\s*,\s*NULL\s*\)'),
     r"op13_proc_mkdir_shared(\1)"),
]


def sweep(top):
    n = 0
    for dp, _dn, fns in os.walk(top):
        for fn in fns:
            if not fn.endswith(".c"):
                continue
            path = os.path.join(dp, fn)
            # 仅处理普通文件：一加源码树含悬空 .c 软链（如 charger/bazel/v1）
            if not os.path.isfile(path):
                continue
            text = open(path, encoding="utf-8", errors="surrogateescape").read()
            if "proc_mkdir" not in text:
                continue
            new = text
            for rx, repl in SWEEPS:
                new = rx.sub(repl, new)
            if new != text:
                open(path, "w", encoding="utf-8", errors="surrogateescape", newline="").write(new)
                n += 1
    return n


def main(argv):
    edits = list(EDITS) + list(MEMCG_V2_EDITS)
    if os.environ.get("OP13_HMBIRD", "0") == "1":
        edits.extend(HMBIRD_EDITS)
    n = sweep(argv[1])
    for dp, _dn, fns in os.walk(argv[1]):
        for edit in edits:
            name, old, new = edit[:3]
            unless = edit[3] if len(edit) > 3 else None
            # 带目录前缀的名称按路径后缀匹配
            base = os.path.basename(name)
            if base not in fns or ("/" in name and not os.path.join(dp, base).endswith("/" + name)):
                continue
            path = os.path.join(dp, base)
            text = open(path, encoding="utf-8", errors="surrogateescape").read()
            if new and new in text:
                continue		# 已应用（部分修改的新文本内包含旧文本）
            if unless and unless in text:
                continue		# 目标文件已具备该改动（如 OnePlus 15 副本）
            if old in text:
                open(path, "w", encoding="utf-8", errors="surrogateescape", newline="").write(text.replace(old, new))
                n += 1
    if n:
        print(f"oplus_fix: {n} changes in {argv[1]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
