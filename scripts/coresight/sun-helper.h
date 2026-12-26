/* SPDX-License-Identifier: GPL-2.0-only */
#include <linux/of.h>

/* ACK calls both helper methods unconditionally. The QMI transaction is
 * issued by the requesting source/sink, after IDs and buffers are ready.
 * The ACK core already owns the runtime PM references for this path.
 */
static int sun_helper_enable(struct coresight_device *csdev, enum cs_mode mode,
			     void *data)
{
	return csdev->dev.parent ? 0 : -ENODEV;
}

static int sun_helper_disable(struct coresight_device *csdev, void *data)
{
	return 0;
}

static const struct coresight_ops_helper sun_helper_methods = {
	.enable = sun_helper_enable,
	.disable = sun_helper_disable,
};

static const struct coresight_ops sun_helper_ops = {
	.helper_ops = &sun_helper_methods,
};
