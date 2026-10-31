import {
  ResponsiveContainer,
  BarChart,
  Bar,
  LineChart,
  Line,
  PieChart,
  Pie,
  XAxis,
  YAxis,
  Tooltip,
  CartesianGrid,
} from "recharts";
import styles from "@/styles/Home.module.css";

const wrapperStyle = { width: "100%", height: 260 };

const tooltipStyle = {
  backgroundColor: "#ffffff",
  border: "1px solid #e2e8f0",
  borderRadius: "8px",
  color: "#0f172a",
  fontSize: "0.8rem",
  boxShadow: "0 4px 12px rgba(15, 23, 42, 0.08)",
};

const barRadius = [4, 4, 0, 0];

export default function InteractiveChart({ chartSpec }) {
  if (!chartSpec || !Array.isArray(chartSpec.data) || chartSpec.data.length === 0) {
    return null;
  }

  const nameKey = chartSpec.nameKey || "label";
  const dataKey = chartSpec.dataKey || "value";

  return (
    <div className={styles.chartContainer}>
      {chartSpec.title && <h4 className={styles.chartTitle}>{chartSpec.title}</h4>}
      <div style={wrapperStyle}>
        <ResponsiveContainer>
          {chartSpec.type === "line" ? (
            <LineChart data={chartSpec.data}>
              <CartesianGrid stroke="#e2e8f0" strokeDasharray="3 3" />
              <XAxis dataKey={nameKey} stroke="#64748b" fontSize={12} />
              <YAxis stroke="#64748b" fontSize={12} />
              <Tooltip contentStyle={tooltipStyle} />
              <Line
                type="monotone"
                dataKey={dataKey}
                stroke="#3b82f6"
                strokeWidth={2}
              />
            </LineChart>
          ) : chartSpec.type === "pie" ? (
            <PieChart>
              <Tooltip contentStyle={tooltipStyle} />
              <Pie
                data={chartSpec.data}
                nameKey={nameKey}
                dataKey={dataKey}
                fill="#3b82f6"
                outerRadius={85}
                label
              />
            </PieChart>
          ) : (
            <BarChart data={chartSpec.data}>
              <CartesianGrid stroke="#e2e8f0" strokeDasharray="3 3" />
              <XAxis dataKey={nameKey} stroke="#64748b" fontSize={12} />
              <YAxis stroke="#64748b" fontSize={12} />
              <Tooltip contentStyle={tooltipStyle} />
              <Bar
                dataKey={dataKey}
                fill="#3b82f6"
                radius={barRadius}
              />
            </BarChart>
          )}
        </ResponsiveContainer>
      </div>
    </div>
  );
}