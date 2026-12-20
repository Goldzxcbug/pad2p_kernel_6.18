// SPDX-License-Identifier: GPL-2.0-only
/* Read SM8750 DDR residency through the vendor qcom_stats driver. */
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <sys/ioctl.h>
#include <unistd.h>

/* src/soc/drivers/soc/qcom/qcom_stats.c uses a pointer-sized ioctl
 * encoding but returns up to 20 records in the caller's buffer.
 */
struct sleep_stats {
	uint32_t type, count;
	uint64_t entered, exited, ticks;
};

#define DDR_STATS_IOCTL _IOR(0x9d, 13, struct sleep_stats *)
#define MODES 20

int main(void)
{
	struct sleep_stats first[MODES] = {0}, last[MODES] = {0};
	uint64_t ticks[MODES] = {0}, total = 0;
	int fd = open("/dev/stats", O_RDONLY | O_CLOEXEC);

	if (fd < 0) {
		perror("/dev/stats");
		return 1;
	}
	if (ioctl(fd, DDR_STATS_IOCTL, first) < 0) {
		perror("DDR_STATS_IOCTL");
		return 1;
	}
	if (sleep(12))
		return 1;
	if (ioctl(fd, DDR_STATS_IOCTL, last) < 0) {
		perror("DDR_STATS_IOCTL");
		return 1;
	}
	close(fd);

	for (int i = 0; i < MODES; i++) {
		if (first[i].type != last[i].type || first[i].ticks > last[i].ticks) {
			fprintf(stderr, "DDR statistics changed layout or reset\n");
			return 1;
		}
		/* Exclude low-power mode records from the frequency histogram. */
		if (((first[i].type >> 8) & 0xff) != 1)
			continue;
		ticks[i] = last[i].ticks - first[i].ticks;
		total += ticks[i];
	}
	if (!total) {
		fprintf(stderr, "No new DDR frequency statistics\n");
		return 1;
	}
	for (int i = 0; i < MODES; i++)
		if (ticks[i])
			printf("%4u MHz  %6.2f%%\n", first[i].type >> 16,
			       100.0 * ticks[i] / total);
	return 0;
}
