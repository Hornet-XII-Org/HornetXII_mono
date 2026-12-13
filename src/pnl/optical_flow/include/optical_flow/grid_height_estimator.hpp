#pragma once

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <limits>
#include <numeric>
#include <stdexcept>
#include <vector>

#include <opencv2/imgproc.hpp>

#include "optical_flow/bottom_calibration.hpp"

namespace auv_flow
{

struct GridHeightSettings
{
  // Known true tile dimensions in metres (square or rectangular; order does not matter).
  double grid_width_m{0.20};
  double grid_length_m{0.20};
  double grid_size_std_m{0.005};      // Manufacturing + grout uncertainty (1 sigma), m
  double aspect_ratio_tol{0.15};      // Max relative error on (L/W) consistency check

  // Physical altitude bounds for body origin above the floor.
  double min_height_m{0.25};
  double max_height_m{4.0};

  // Strict grid-corner detector tuning (evaluated on <= 640 px working width).
  double min_grout_contrast{10.0};    // Minimum black-hat intensity above background
  double min_line_length_px{35.0};    // HoughLinesP minLineLength
  double max_line_gap_px{12.0};       // HoughLinesP maxLineGap
  int hough_threshold{28};            // HoughLinesP accumulator threshold
  double angle_tol_deg{10.0};         // Grouping tolerance around dominant orthogonal lines
  double segment_margin_px{20.0};     // Allowed extension past segment endpoints
  double merge_radius_px{8.0};        // Merge radius for duplicate grout crossings

  // Lattice spacing & uncertainty parameters.
  int min_axis_edges{4};              // Minimum valid single-step edges per grid axis
  double lateral_tol_ratio{0.15};     // Max lateral offset / axial step in normalized plane
  double grid_corner_std_px{1.2};     // Sub-pixel + grout width localization floor, px
  double focal_relative_std{0.01};    // Relative focal uncertainty (match MetricSettings)
  double min_ray_cosine{0.2};         // Reject rays too close to horizontal

  // Temporal 1D Kalman filter & coasting covariance parameters.
  double min_height_std_m{0.06};      // Lower bound on reported height_std_m
  double max_height_std_m{0.60};      // Upper bound on coasted height_std_m
  double height_process_std_mps{0.25}; // Random-walk std for vertical motion + floor slope
  double max_grid_coast_s{3.0};       // Max coast time before declaring lock stale
  double innovation_gate_sigma{3.0};  // Mahalanobis gate for outlier rejection
  int relock_outlier_count{3};        // Consecutive outliers that trigger re-initialization

  void validate() const
  {
    for (double v : {grid_width_m, grid_length_m, grid_size_std_m, aspect_ratio_tol,
      min_height_m, max_height_m, min_grout_contrast, min_line_length_px, max_line_gap_px,
      angle_tol_deg, segment_margin_px, merge_radius_px, lateral_tol_ratio,
      grid_corner_std_px, focal_relative_std, min_ray_cosine, min_height_std_m,
      max_height_std_m, height_process_std_mps, max_grid_coast_s, innovation_gate_sigma})
    {
      if (!std::isfinite(v) || v <= 0.0) {
        throw std::runtime_error("GridHeightSettings parameters must be finite and positive");
      }
    }
    if (min_height_m >= max_height_m || min_height_std_m > max_height_std_m ||
      min_axis_edges < 2 || hough_threshold < 5 || min_ray_cosine >= 1.0 ||
      relock_outlier_count < 1)
    {
      throw std::runtime_error("Invalid GridHeightSettings bounds or thresholds");
    }
  }
};

struct GridHeightEstimate
{
  bool valid{false};              // True if filtered height is usable (fresh lock or coasting)
  bool fresh_lock{false};         // True if current frame produced a validated grid measurement
  double body_height_m{0.0};      // Filtered body-origin height above floor
  double height_std_m{0.0};       // Effective 1-sigma uncertainty to pass to estimateMetric()
  double previous_cov_m2{0.0};  // Adjacent filtered errors, before std clamping
  bool relocked{false};
  double raw_body_height_m{0.0};  // Unfiltered single-frame estimate (when fresh_lock == true)
  double raw_height_std_m{0.0};   // Single-frame uncertainty (when fresh_lock == true)
  double measured_aspect{0.0};    // Measured d_long / d_short (for diagnostics)
  double coast_age_s{0.0};        // Seconds since last fresh grid lock
  int edges_short{0};             // Fundamental edges found along short tile axis
  int edges_long{0};              // Fundamental edges found along long tile axis
  std::vector<cv::Point2f> grid_corners;  // Strict grid corners in full-image pixel coordinates
};

class GridHeightEstimator
{
public:
  explicit GridHeightEstimator(const GridHeightSettings & settings = {})
  : settings_(settings)
  {
    settings_.validate();
  }

  void configure(const GridHeightSettings & settings)
  {
    settings.validate();
    settings_ = settings;
    reset();
  }

  void reset()
  {
    initialized_ = false;
    filtered_height_m_ = 0.0;
    height_var_m2_ = 0.0;
    last_sys_var_m2_ = 0.0;
    last_stamp_ns_ = 0;
    last_lock_stamp_ns_ = 0;
    consecutive_outliers_ = 0;
  }

  GridHeightEstimate update(
    const cv::Mat & gray, int64_t stamp_ns,
    const Orientation & orientation, const BottomCalibration & calibration)
  {
    GridHeightEstimate out;
    const double previous_sys = last_sys_var_m2_;
    double cross_var = height_var_m2_;

    // 1. Predict filter covariance forward in time.
    if (initialized_ && last_stamp_ns_ > 0 && stamp_ns > last_stamp_ns_) {
      const double dt = static_cast<double>(stamp_ns - last_stamp_ns_) * 1e-9;
      if (dt > 0.0 && dt < 5.0) {
        const double q = settings_.height_process_std_mps;
        height_var_m2_ += q * q * dt;
      }
    }
    last_stamp_ns_ = stamp_ns;

    // 2. Strictly detect grout-grid intersections in full-image pixel coordinates.
    out.grid_corners = detectStrictGridCorners(gray);

    // 3. Project corners to unit-height horizontal plane and solve rectangular spacing.
    RawMeasurement meas;
    if (out.grid_corners.size() >= 6) {
      meas = solveFromNormalizedGrid(out.grid_corners, orientation, calibration);
    }

    if (meas.ok) {
      out.raw_body_height_m = meas.body_height_m;
      out.raw_height_std_m = std::sqrt(meas.rand_var_m2 + meas.sys_var_m2);
      out.measured_aspect = meas.measured_aspect;
      out.edges_short = meas.edges_short;
      out.edges_long = meas.edges_long;

      if (!initialized_) {
        filtered_height_m_ = meas.body_height_m;
        height_var_m2_ = meas.rand_var_m2;
        last_sys_var_m2_ = meas.sys_var_m2;
        initialized_ = true;
        last_lock_stamp_ns_ = stamp_ns;
        consecutive_outliers_ = 0;
        out.fresh_lock = true;
      } else {
        const double innov = meas.body_height_m - filtered_height_m_;
        const double s_var = height_var_m2_ + meas.rand_var_m2;
        const bool in_gate = (innov * innov) <=
          (settings_.innovation_gate_sigma * settings_.innovation_gate_sigma * s_var);

        if (in_gate) {
          const double gain = height_var_m2_ / s_var;
          cross_var *= 1.0 - gain;
          filtered_height_m_ += gain * innov;
          height_var_m2_ = (1.0 - gain) * height_var_m2_;
          last_sys_var_m2_ = meas.sys_var_m2;
          last_lock_stamp_ns_ = stamp_ns;
          consecutive_outliers_ = 0;
          out.fresh_lock = true;
        } else {
          ++consecutive_outliers_;
          if (consecutive_outliers_ >= settings_.relock_outlier_count) {
            out.relocked = true;
            // Persistent height shift (e.g., swimming over a ledge): re-lock.
            filtered_height_m_ = meas.body_height_m;
            height_var_m2_ = meas.rand_var_m2;
            last_sys_var_m2_ = meas.sys_var_m2;
            last_lock_stamp_ns_ = stamp_ns;
            consecutive_outliers_ = 0;
            out.fresh_lock = true;
          }
        }
      }
    }

    // 4. Populate output (fresh lock or coasting within max_grid_coast_s).
    if (initialized_) {
      out.coast_age_s = std::max(0.0,
        static_cast<double>(stamp_ns - last_lock_stamp_ns_) * 1e-9);
      if (out.coast_age_s <= settings_.max_grid_coast_s) {
        out.valid = true;
        out.body_height_m = filtered_height_m_;
        // Approximate systematic grid scale error as common to both images.
        out.previous_cov_m2 = cross_var + std::sqrt(previous_sys * last_sys_var_m2_);
        const double eff_std = std::sqrt(height_var_m2_ + last_sys_var_m2_);
        out.height_std_m = std::clamp(
          eff_std, settings_.min_height_std_m, settings_.max_height_std_m);
      }
    }
    return out;
  }

private:
  struct RawMeasurement
  {
    bool ok{false};
    double body_height_m{0.0};
    double rand_var_m2{0.0};
    double sys_var_m2{0.0};
    double measured_aspect{0.0};
    int edges_short{0};
    int edges_long{0};
  };

  struct AxisStats
  {
    bool ok{false};
    double median{0.0};
    double mad_std{0.0};
    int count{0};
  };

  static double wrapPi(double rad)
  {
    rad = std::fmod(rad, CV_PI);
    return rad < 0.0 ? rad + CV_PI : rad;
  }

  static double angleDiffPi(double a, double b)
  {
    const double d = std::abs(wrapPi(a) - wrapPi(b));
    return std::min(d, CV_PI - d);
  }

  static double medianOf(std::vector<double> values)
  {
    const size_t n = values.size();
    std::nth_element(values.begin(), values.begin() + n / 2, values.end());
    double med = values[n / 2];
    if (n % 2 == 0) {
      const auto max_lower = std::max_element(values.begin(), values.begin() + n / 2);
      med = 0.5 * (med + *max_lower);
    }
    return med;
  }

  // Strictly detect dark grout cross-junctions (rejects lane edges & speckle).
  std::vector<cv::Point2f> detectStrictGridCorners(const cv::Mat & gray) const
  {
    cv::Mat work;
    if (gray.cols > 640) {
      cv::resize(gray, work, cv::Size(640,
        std::max(1, static_cast<int>(std::lround(gray.rows * 640.0 / gray.cols)))),
        0, 0, cv::INTER_AREA);
    } else {
      work = gray;
    }

    cv::Mat blurred, grout, mask;
    cv::GaussianBlur(work, blurred, cv::Size(3, 3), 0.0);
    const int ksize = std::clamp(2 * (work.cols / 120) + 1, 9, 15);
    const cv::Mat kernel = cv::getStructuringElement(
      cv::MORPH_ELLIPSE, cv::Size(ksize, ksize));
    cv::morphologyEx(blurred, grout, cv::MORPH_BLACKHAT, kernel);

    cv::Scalar mean_val, std_val;
    cv::meanStdDev(grout, mean_val, std_val);
    const double thresh = std::max(settings_.min_grout_contrast,
      mean_val[0] + 1.5 * std_val[0]);
    cv::threshold(grout, mask, thresh, 255, cv::THRESH_BINARY);

    std::vector<cv::Vec4i> segments;
    cv::HoughLinesP(mask, segments, 1.0, CV_PI / 180.0,
      settings_.hough_threshold, settings_.min_line_length_px, settings_.max_line_gap_px);
    if (segments.size() < 4) {return {};}

    // 180-bin length-weighted orientation histogram over [0, 180) degrees.
    std::array<double, 180> hist{};
    for (const auto & s : segments) {
      const double dx = s[2] - s[0], dy = s[3] - s[1];
      const double len = std::hypot(dx, dy);
      const double deg = wrapPi(std::atan2(dy, dx)) * (180.0 / CV_PI);
      const int bin = static_cast<int>(std::floor(deg)) % 180;
      hist[bin] += len;
    }

    std::array<double, 180> smooth{};
    constexpr std::array<double, 5> w = {1.0, 2.0, 3.0, 2.0, 1.0};
    for (int i = 0; i < 180; ++i) {
      double acc = 0.0;
      for (int k = -2; k <= 2; ++k) {
        acc += w[static_cast<size_t>(k + 2)] * hist[(i + k + 180) % 180];
      }
      smooth[i] = acc;
    }

    const int peak1 = static_cast<int>(
      std::max_element(smooth.begin(), smooth.end()) - smooth.begin());
    if (smooth[peak1] <= 0.0) {return {};}

    // Require an orthogonal second family within 90 +/- 12 degrees.
    int peak2 = (peak1 + 90) % 180;
    double best2 = -1.0;
    for (int d = -12; d <= 12; ++d) {
      const int b = (peak1 + 90 + d + 180) % 180;
      if (smooth[b] > best2) {
        best2 = smooth[b];
        peak2 = b;
      }
    }
    if (best2 < 0.15 * smooth[peak1]) {return {};}

    const double theta1 = peak1 * (CV_PI / 180.0);
    const double theta2 = peak2 * (CV_PI / 180.0);
    const double tol_rad = settings_.angle_tol_deg * (CV_PI / 180.0);

    std::vector<cv::Vec4i> family_a, family_b;
    for (const auto & s : segments) {
      const double ang = wrapPi(std::atan2(static_cast<double>(s[3] - s[1]),
        static_cast<double>(s[2] - s[0])));
      if (angleDiffPi(ang, theta1) <= tol_rad) {
        family_a.push_back(s);
      } else if (angleDiffPi(ang, theta2) <= tol_rad) {
        family_b.push_back(s);
      }
    }
    if (family_a.size() < 2 || family_b.size() < 2) {return {};}

    // Helper: check if grout mask is active within a 3x3 box at (x, y).
    auto hasGrout = [&](double x, double y) -> bool {
        const int cx = static_cast<int>(std::lround(x));
        const int cy = static_cast<int>(std::lround(y));
        for (int dy = -2; dy <= 2; ++dy) {
          for (int dx = -2; dx <= 2; ++dx) {
            const int px = cx + dx, py = cy + dy;
            if (px >= 0 && py >= 0 && px < mask.cols && py < mask.rows &&
              mask.at<unsigned char>(py, px) > 0)
            {
              return true;
            }
          }
        }
        return false;
      };

    // Intersect every Family A line with every Family B line + verify cross-junction.
    const double margin = 6.0;
    const double arm = 6.0;
    std::vector<cv::Point2f> raw_hits;
    for (const auto & a : family_a) {
      const double ax = a[0], ay = a[1];
      const double dax = a[2] - a[0], day = a[3] - a[1];
      const double la = std::hypot(dax, day);
      if (la < 1.0) {continue;}
      const double uax = dax / la, uay = day / la;

      for (const auto & b : family_b) {
        const double bx = b[0], by = b[1];
        const double dbx = b[2] - b[0], dby = b[3] - b[1];
        const double lb = std::hypot(dbx, dby);
        if (lb < 1.0) {continue;}
        const double det = dax * dby - day * dbx;
        if (std::abs(det) < 1e-6) {continue;}

        const double t = ((bx - ax) * dby - (by - ay) * dbx) / det;
        const double u = ((bx - ax) * day - (by - ay) * dax) / det;
        const double ext_a = settings_.segment_margin_px / la;
        const double ext_b = settings_.segment_margin_px / lb;
        if (t < -ext_a || t > 1.0 + ext_a || u < -ext_b || u > 1.0 + ext_b) {continue;}

        const double ix = ax + t * dax;
        const double iy = ay + t * day;
        if (ix < margin || iy < margin || ix >= work.cols - margin || iy >= work.rows - margin) {
          continue;
        }
        if (!hasGrout(ix, iy)) {continue;}

        // Require grout support on at least 3 of the 4 orthogonal cross arms.
        const double ubx = dbx / lb, uby = dby / lb;
        int arms = 0;
        arms += hasGrout(ix + arm * uax, iy + arm * uay) ? 1 : 0;
        arms += hasGrout(ix - arm * uax, iy - arm * uay) ? 1 : 0;
        arms += hasGrout(ix + arm * ubx, iy + arm * uby) ? 1 : 0;
        arms += hasGrout(ix - arm * ubx, iy - arm * uby) ? 1 : 0;
        if (arms >= 3) {
          raw_hits.emplace_back(static_cast<float>(ix), static_cast<float>(iy));
        }
      }
    }

    if (raw_hits.empty()) {return {};}

    // Merge duplicate crossings within merge_radius_px into single cluster centroids.
    const double merge_r2 = settings_.merge_radius_px * settings_.merge_radius_px;
    std::vector<cv::Point2d> sum_pts;
    std::vector<int> counts;
    for (const auto & p : raw_hits) {
      size_t best_idx = sum_pts.size();
      double best_d2 = merge_r2;
      for (size_t i = 0; i < sum_pts.size(); ++i) {
        const cv::Point2d c = sum_pts[i] / static_cast<double>(counts[i]);
        const double d2 = (p.x - c.x) * (p.x - c.x) + (p.y - c.y) * (p.y - c.y);
        if (d2 < best_d2) {
          best_d2 = d2;
          best_idx = i;
        }
      }
      if (best_idx == sum_pts.size()) {
        sum_pts.emplace_back(p.x, p.y);
        counts.push_back(1);
      } else {
        sum_pts[best_idx].x += p.x;
        sum_pts[best_idx].y += p.y;
        ++counts[best_idx];
      }
    }

    std::vector<cv::Point2f> corners;
    corners.reserve(sum_pts.size());
    for (size_t i = 0; i < sum_pts.size(); ++i) {
      corners.emplace_back(
        static_cast<float>(sum_pts[i].x / counts[i]),
        static_cast<float>(sum_pts[i].y / counts[i]));
    }

    // Sub-pixel refinement on smoothed grayscale image.
    cv::cornerSubPix(blurred, corners, cv::Size(5, 5), cv::Size(-1, -1),
      cv::TermCriteria(cv::TermCriteria::EPS + cv::TermCriteria::COUNT, 20, 0.01));

    // Scale coordinates back to full calibrated image pixels.
    const double sx = static_cast<double>(gray.cols) / work.cols;
    const double sy = static_cast<double>(gray.rows) / work.rows;
    for (auto & p : corners) {
      p.x = static_cast<float>(p.x * sx);
      p.y = static_cast<float>(p.y * sy);
    }
    return corners;
  }

  // Extract fundamental single-step spacing (rejecting 2x skipped-corner harmonics).
  AxisStats extractFundamentalSpacing(std::vector<double> lengths) const
  {
    AxisStats stats;
    if (static_cast<int>(lengths.size()) < settings_.min_axis_edges) {return stats;}
    std::sort(lengths.begin(), lengths.end());

    // Find the smallest well-supported mode within a +/-15% relative window.
    size_t best_start = 0, best_end = 0;
    size_t max_count = 0;
    for (size_t i = 0; i < lengths.size(); ++i) {
      const double upper = lengths[i] * 1.25;
      size_t j = i;
      while (j < lengths.size() && lengths[j] <= upper) {++j;}
      if (j - i > max_count) {
        max_count = j - i;
        best_start = i;
        best_end = j;
      }
    }
    // Prefer a lower fundamental cluster if it has >= 40% of the densest cluster's support.
    for (size_t i = 0; i < best_start; ++i) {
      const double upper = lengths[i] * 1.25;
      size_t j = i;
      while (j < lengths.size() && lengths[j] <= upper) {++j;}
      if (static_cast<int>(j - i) >= settings_.min_axis_edges &&
        (j - i) * 5 >= max_count * 2)
      {
        best_start = i;
        best_end = j;
        break;
      }
    }

    if (static_cast<int>(best_end - best_start) < settings_.min_axis_edges) {return stats;}
    std::vector<double> cluster(lengths.begin() + static_cast<ptrdiff_t>(best_start),
      lengths.begin() + static_cast<ptrdiff_t>(best_end));
    const double med = medianOf(cluster);
    std::vector<double> abs_dev;
    abs_dev.reserve(cluster.size());
    for (double v : cluster) {abs_dev.push_back(std::abs(v - med));}

    stats.ok = true;
    stats.median = med;
    stats.mad_std = 1.4826 * medianOf(abs_dev);
    stats.count = static_cast<int>(cluster.size());
    return stats;
  }

  RawMeasurement solveFromNormalizedGrid(
    const std::vector<cv::Point2f> & corners,
    const Orientation & orientation, const BottomCalibration & calibration) const
  {
    RawMeasurement out;
    const cv::Matx33d inv_k = calibration.k.inv();
    const cv::Matx33d r_wb = rotation(orientation.q);
    const cv::Matx33d r_wc = r_wb * calibration.r_bc;

    // 1. Project every strict corner onto the unit-height horizontal plane (z = -1).
    std::vector<cv::Vec2d> pts;
    pts.reserve(corners.size());
    for (const auto & p : corners) {
      const cv::Vec3d ray = r_wc * (inv_k * cv::Vec3d(p.x, p.y, 1.0));
      if (!finite(ray) || ray[2] / cv::norm(ray) >= -settings_.min_ray_cosine) {continue;}
      pts.emplace_back(-ray[0] / ray[2], -ray[1] / ray[2]);
    }
    if (pts.size() < 6) {return out;}

    const double tile_short = std::min(settings_.grid_width_m, settings_.grid_length_m);
    const double tile_long = std::max(settings_.grid_width_m, settings_.grid_length_m);
    const double d_min_bound = 0.6 * tile_short / settings_.max_height_m;
    const double d_max_bound = 1.6 * tile_long / settings_.min_height_m;

    // 2. Find dominant lattice axis in the normalized plane (weighted by 1 / dist).
    std::array<double, 180> hist{};
    for (size_t i = 0; i < pts.size(); ++i) {
      for (size_t j = i + 1; j < pts.size(); ++j) {
        const cv::Vec2d diff = pts[j] - pts[i];
        const double dist = cv::norm(diff);
        if (dist < d_min_bound || dist > d_max_bound) {continue;}
        const double deg = wrapPi(std::atan2(diff[1], diff[0])) * (180.0 / CV_PI);
        const int bin = static_cast<int>(std::floor(deg)) % 180;
        hist[bin] += 1.0 / dist;
      }
    }

    std::array<double, 180> smooth{};
    constexpr std::array<double, 5> w = {1.0, 2.0, 3.0, 2.0, 1.0};
    for (int i = 0; i < 180; ++i) {
      double acc = 0.0;
      for (int k = -2; k <= 2; ++k) {
        acc += w[static_cast<size_t>(k + 2)] * hist[(i + k + 180) % 180];
      }
      smooth[i] = acc;
    }

    const int best_bin = static_cast<int>(
      std::max_element(smooth.begin(), smooth.end()) - smooth.begin());
    if (smooth[best_bin] <= 0.0) {return out;}

    const double phi1 = best_bin * (CV_PI / 180.0);
    const cv::Vec2d e1(std::cos(phi1), std::sin(phi1));
    const cv::Vec2d e2(-std::sin(phi1), std::cos(phi1));

    // 3. Collect immediate +/- nearest-neighbor step lengths along e1 and e2.
    auto collectEdges = [&](const cv::Vec2d & axis, const cv::Vec2d & perp) {
        std::vector<double> edges;
        edges.reserve(pts.size() * 2);
        for (size_t i = 0; i < pts.size(); ++i) {
          double best_pos = std::numeric_limits<double>::infinity();
          double best_neg = std::numeric_limits<double>::infinity();
          for (size_t j = 0; j < pts.size(); ++j) {
            if (i == j) {continue;}
            const cv::Vec2d d = pts[j] - pts[i];
            const double axial = d.dot(axis);
            const double abs_axial = std::abs(axial);
            if (abs_axial < d_min_bound || abs_axial > d_max_bound) {continue;}
            if (std::abs(d.dot(perp)) > settings_.lateral_tol_ratio * abs_axial) {continue;}
            if (axial > 0.0 && abs_axial < best_pos) {best_pos = abs_axial;}
            if (axial < 0.0 && abs_axial < best_neg) {best_neg = abs_axial;}
          }
          if (std::isfinite(best_pos)) {edges.push_back(best_pos);}
          if (std::isfinite(best_neg)) {edges.push_back(best_neg);}
        }
        return edges;
      };

    const AxisStats a1 = extractFundamentalSpacing(collectEdges(e1, e2));
    const AxisStats a2 = extractFundamentalSpacing(collectEdges(e2, e1));
    if (!a1.ok || !a2.ok) {return out;}

    // 4. Match shorter/longer spacings to (tile_short, tile_long) and verify aspect ratio.
    const AxisStats & s_short = (a1.median <= a2.median) ? a1 : a2;
    const AxisStats & s_long = (a1.median <= a2.median) ? a2 : a1;
    const double true_aspect = tile_long / tile_short;
    const double meas_aspect = s_long.median / s_short.median;
    if (std::abs(meas_aspect - true_aspect) / true_aspect > settings_.aspect_ratio_tol) {
      return out;
    }

    // 5. Compute per-axis camera height and random variance.
    const double f_eff = 0.5 * (calibration.k(0, 0) + calibration.k(1, 1));
    const double corner_norm_var =
      (settings_.grid_corner_std_px / f_eff) * (settings_.grid_corner_std_px / f_eff);

    auto axisHeightAndRandVar = [&](double tile_m, const AxisStats & st) {
        const double h = tile_m / st.median;
        const double n_eff = std::min(static_cast<double>(st.count), 25.0);
        const double d_var = (st.mad_std * st.mad_std) / n_eff + corner_norm_var;
        const double h_var = h * h * (d_var / (st.median * st.median));
        return std::pair<double, double>{h, std::max(h_var, 1e-6)};
      };

    const auto [h1, var1] = axisHeightAndRandVar(tile_short, s_short);
    const auto [h2, var2] = axisHeightAndRandVar(tile_long, s_long);

    // Inverse-variance weighted fusion of both axes.
    const double w1 = 1.0 / var1;
    const double w2 = 1.0 / var2;
    const double h_cam = (w1 * h1 + w2 * h2) / (w1 + w2);
    const double rand_var = 1.0 / (w1 + w2);

    // Systematic variance: tile-size tolerance + focal scale + axis disagreement.
    const double rel_tile = settings_.grid_size_std_m / tile_short;
    const double rel_focal = settings_.focal_relative_std;
    const double axis_diff = 0.5 * (h1 - h2);
    const double sys_var =
      h_cam * h_cam * (rel_tile * rel_tile + rel_focal * rel_focal) +
      axis_diff * axis_diff;

    // Convert camera altitude to body-origin altitude (inverse of metric_estimator.hpp).
    const double h_body = h_cam - (r_wb * calibration.t_bc)[2];
    if (!std::isfinite(h_body) ||
      h_body < settings_.min_height_m || h_body > settings_.max_height_m)
    {
      return out;
    }

    out.ok = true;
    out.body_height_m = h_body;
    out.rand_var_m2 = rand_var;
    out.sys_var_m2 = sys_var;
    out.measured_aspect = meas_aspect;
    out.edges_short = s_short.count;
    out.edges_long = s_long.count;
    return out;
  }

  GridHeightSettings settings_;
  bool initialized_{false};
  double filtered_height_m_{0.0};
  double height_var_m2_{0.0};
  double last_sys_var_m2_{0.0};
  int64_t last_stamp_ns_{0};
  int64_t last_lock_stamp_ns_{0};
  int consecutive_outliers_{0};
};

}  // namespace auv_flow