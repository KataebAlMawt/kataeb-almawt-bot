import os
import sqlite3
import asyncio
from datetime import datetime

import discord
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()

TOKEN = os.getenv("DISCORD_TOKEN")
DB_PATH = os.getenv("DB_PATH", "kataeb.db")

# الحساب الرئيسي المسموح له بإدارة رتبة مشرف
OWNER_IDS = {593054207196790814}
STAFF_ROLE_NAME = "مشرف"
MAIN_ROLE_NAME = "مشرف رئيسي"

# الحدود القصوى لكل تسجيل
LIMITS = {
    "الأحجار": 50,
    "السيارات": 10,
}

intents = discord.Intents.default()
intents.guilds = True
intents.members = True
intents.message_content = True

bot = commands.Bot(command_prefix="!", intents=intents)
views_registered = False


def db():
    return sqlite3.connect(DB_PATH)


def setup_database():
    # جدول جديد مستقل للإحصائيات الجديدة؛ لا يمس جدول reports القديم.
    with db() as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS new_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                username TEXT NOT NULL,
                kind TEXT NOT NULL,
                quantity INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                image_url TEXT NOT NULL,
                message_id INTEGER
            )
        """)


def is_staff(member):
    return (
        member.id in OWNER_IDS
        or any(role.name == STAFF_ROLE_NAME for role in getattr(member, "roles", []))
    )


async def ensure_staff_role(guild):
    staff_role = discord.utils.get(guild.roles, name=STAFF_ROLE_NAME)
    if staff_role is None:
        staff_role = await guild.create_role(
            name=STAFF_ROLE_NAME,
            mentionable=False,
            reason="إنشاء رتبة مشرف لبوت كتائب الموت"
        )

    # رتبة منفصلة لصاحب الحساب الرئيسي حتى يستطيع منح رتبة مشرف
    # من واجهة Discord؛ يجب أن تكون أعلى من رتبة مشرف وأدنى من رتبة البوت.
    main_role = discord.utils.get(guild.roles, name=MAIN_ROLE_NAME)
    if main_role is None:
        main_role = await guild.create_role(
            name=MAIN_ROLE_NAME,
            permissions=discord.Permissions(manage_roles=True),
            mentionable=False,
            reason="إنشاء رتبة المشرف الرئيسي"
        )
    elif not main_role.permissions.manage_roles:
        await main_role.edit(
            permissions=discord.Permissions(manage_roles=True),
            reason="تفعيل إدارة الرتب للمشرف الرئيسي"
        )

    try:
        if main_role.position <= staff_role.position:
            await main_role.edit(position=staff_role.position + 1)
    except discord.Forbidden:
        print("تعذر ترتيب الرتب: ارفع رتبة البوت أعلى الرتبتين.")

    for owner_id in OWNER_IDS:
        member = guild.get_member(owner_id)
        if member is None:
            try:
                member = await guild.fetch_member(owner_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                member = None

        if member:
            try:
                roles_to_add = [
                    role for role in (staff_role, main_role)
                    if role not in member.roles
                ]
                if roles_to_add:
                    await member.add_roles(
                        *roles_to_add,
                        reason="منح رتب المشرف الرئيسي والمشرف"
                    )
            except discord.Forbidden:
                print("تعذر منح الرتب: ارفع رتبة البوت فوق الرتب المطلوبة.")
            except discord.HTTPException as error:
                print(f"تعذر منح الرتب: {error}")


class ReportModal(discord.ui.Modal):
    def __init__(self, kind):
        super().__init__(title=f"تسجيل {kind}")
        self.kind = kind
        self.quantity = discord.ui.TextInput(
            label=f"الكمية (من 1 إلى {LIMITS[kind]})",
            placeholder=f"أدخل رقماً لا يتجاوز {LIMITS[kind]}",
            max_length=3
        )
        self.add_item(self.quantity)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            quantity = int(self.quantity.value)
        except ValueError:
            await interaction.response.send_message(
                "أدخل رقماً صحيحاً فقط.", ephemeral=True
            )
            return

        if quantity < 1 or quantity > LIMITS[self.kind]:
            await interaction.response.send_message(
                f"الكمية المسموحة من 1 إلى {LIMITS[self.kind]} فقط.",
                ephemeral=True
            )
            return

        await interaction.response.send_message(
            "أرسل صورة الإثبات الآن كرسالة مرفقة في هذا الروم خلال 3 دقائق. "
            "يجب أن تكون الصورة واضحة وتُظهر تفاصيل الإنجاز ووقت اللعبة.",
            ephemeral=True
        )

        asyncio.create_task(
            collect_proof(interaction, self.kind, quantity)
        )


class WorkPanel(discord.ui.View):
    def __init__(self, kind):
        super().__init__(timeout=None)
        self.kind = kind
        button = discord.ui.Button(
            label=f"تسجيل {kind}",
            style=discord.ButtonStyle.primary,
            emoji="⛏️" if kind == "الأحجار" else "🚘",
            custom_id=f"kataeb:register:{kind}"
        )
        button.callback = self.open_modal
        self.add_item(button)

    async def open_modal(self, interaction: discord.Interaction):
        await interaction.response.send_modal(ReportModal(self.kind))


class ReviewView(discord.ui.View):
    def __init__(self, report_id):
        super().__init__(timeout=None)
        self.report_id = report_id

        approve = discord.ui.Button(
            label="قبول",
            style=discord.ButtonStyle.success,
            custom_id=f"kataeb:approve:{report_id}"
        )
        reject = discord.ui.Button(
            label="رفض",
            style=discord.ButtonStyle.danger,
            custom_id=f"kataeb:reject:{report_id}"
        )
        approve.callback = self.approve_report
        reject.callback = self.reject_report
        self.add_item(approve)
        self.add_item(reject)

    async def finish_review(self, interaction, status, label):
        if not is_staff(interaction.user):
            await interaction.response.send_message(
                "هذه الخاصية مخصصة للمشرفين فقط.", ephemeral=True
            )
            return

        with db() as con:
            row = con.execute(
                "SELECT status FROM new_reports WHERE id=?",
                (self.report_id,)
            ).fetchone()

            if not row:
                await interaction.response.send_message(
                    "لم يتم العثور على هذا التسجيل.", ephemeral=True
                )
                return

            if row[0] != "pending":
                await interaction.response.send_message(
                    "تمت مراجعة هذا التسجيل مسبقاً.", ephemeral=True
                )
                return

            con.execute(
                "UPDATE new_reports SET status=? WHERE id=?",
                (status, self.report_id)
            )

        embed = interaction.message.embeds[0]
        embed.set_field_at(
            5,
            name="الحالة",
            value=f"{label} بواسطة {interaction.user.display_name}",
            inline=False
        )
        await interaction.response.edit_message(embed=embed, view=None)

    async def approve_report(self, interaction: discord.Interaction):
        await self.finish_review(interaction, "approved", "✅ مقبول")

    async def reject_report(self, interaction: discord.Interaction):
        await self.finish_review(interaction, "rejected", "❌ مرفوض")


async def collect_proof(interaction, kind, quantity):
    def check(message):
        return (
            message.author.id == interaction.user.id
            and message.channel.id == interaction.channel_id
            and len(message.attachments) > 0
            and any(
                (attachment.content_type or "").startswith("image/")
                or attachment.filename.lower().endswith(
                    (".png", ".jpg", ".jpeg", ".webp")
                )
                for attachment in message.attachments
            )
        )

    try:
        proof_message = await bot.wait_for("message", check=check, timeout=180)
    except asyncio.TimeoutError:
        try:
            await interaction.followup.send(
                "انتهت مهلة رفع الإثبات. اضغط زر التسجيل وحاول مرة أخرى.",
                ephemeral=True
            )
        except discord.HTTPException:
            pass
        return

    attachment = next(
        (
            item for item in proof_message.attachments
            if (item.content_type or "").startswith("image/")
            or item.filename.lower().endswith((".png", ".jpg", ".jpeg", ".webp"))
        ),
        None
    )

    if attachment is None:
        return

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db() as con:
        cursor = con.execute("""
            INSERT INTO new_reports
            (user_id, username, kind, quantity, channel_id, created_at, status, image_url)
            VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)
        """, (
            interaction.user.id,
            interaction.user.display_name,
            kind,
            quantity,
            interaction.channel_id,
            now,
            attachment.url
        ))
        report_id = cursor.lastrowid

    embed = discord.Embed(
        title="📋 تسجيل إنجاز جديد",
        color=discord.Color.orange()
    )
    embed.add_field(name="رقم التسجيل", value=f"#{report_id}")
    embed.add_field(name="العضو", value=interaction.user.mention)
    embed.add_field(name="نوع العمل", value=kind)
    embed.add_field(name="الكمية", value=str(quantity))
    embed.add_field(name="التاريخ والوقت", value=now, inline=False)
    embed.add_field(name="الحالة", value="⏳ بانتظار اعتماد المشرف", inline=False)
    embed.set_image(url=attachment.url)

    report_message = await interaction.channel.send(
        embed=embed,
        view=ReviewView(report_id)
    )

    with db() as con:
        con.execute(
            "UPDATE new_reports SET message_id=? WHERE id=?",
            (report_message.id, report_id)
        )

    try:
        await interaction.followup.send(
            f"تم استلام الإثبات وتسجيل العملية برقم #{report_id}. "
            "بانتظار مراجعة المشرف.",
            ephemeral=True
        )
    except discord.HTTPException:
        pass


@bot.command(name="setup_work")
async def setup_work(ctx):
    if not is_staff(ctx.author):
        await ctx.send("هذا الأمر مخصص للمشرفين فقط.")
        return

    channel_name = ctx.channel.name
    if "تجميع" in channel_name or "احجار" in channel_name or "أحجار" in channel_name:
        kind = "الأحجار"
    elif "سرقة" in channel_name or "سيارات" in channel_name:
        kind = "السيارات"
    else:
        await ctx.send("استخدم الأمر داخل روم تجميع الأحجار أو سرقة السيارات.")
        return

    await ctx.send(
        f"**لوحة تسجيل {kind}**\nاضغط الزر أدناه لتسجيل إنجازك وإرفاق صورة الإثبات.",
        view=WorkPanel(kind)
    )


@bot.command(name="stats")
async def stats(ctx):
    if not is_staff(ctx.author):
        await ctx.send("عرض الإحصائيات مخصص للمشرفين فقط.")
        return

    with db() as con:
        rows = con.execute("""
            SELECT username, kind, SUM(quantity)
            FROM new_reports
            WHERE status='approved'
            GROUP BY user_id, username, kind
            ORDER BY username
        """).fetchall()

    if not rows:
        await ctx.send("لا توجد إنجازات معتمدة في الإحصائيات الجديدة حتى الآن.")
        return

    members = {}
    for username, kind, total in rows:
        members.setdefault(username, {"الأحجار": 0, "السيارات": 0})
        members[username][kind] = int(total or 0)

    lines = ["📊 **إحصائيات كتائب الموت الجديدة**", ""]
    for username, totals in members.items():
        lines.append(f"👤 **{username}**")
        lines.append(f"⛏️ الأحجار: **{totals['الأحجار']}**")
        lines.append(f"🚘 السيارات: **{totals['السيارات']}**")
        lines.append("")

    output = "\n".join(lines)
    for start in range(0, len(output), 1900):
        await ctx.send(output[start:start + 1900])


@bot.event
async def on_ready():
    global views_registered
    setup_database()

    for guild in bot.guilds:
        await ensure_staff_role(guild)

    if not views_registered:
        bot.add_view(WorkPanel("الأحجار"))
        bot.add_view(WorkPanel("السيارات"))

        with db() as con:
            pending = con.execute(
                "SELECT id FROM new_reports WHERE status='pending'"
            ).fetchall()

        for (report_id,) in pending:
            bot.add_view(ReviewView(report_id))

        views_registered = True

    print(f"Bot is online: {bot.user}")


@bot.event
async def on_message(message):
    if message.author.bot:
        return
    await bot.process_commands(message)


if not TOKEN:
    raise RuntimeError("لم يتم العثور على DISCORD_TOKEN في متغيرات Railway.")

bot.run(TOKEN)
